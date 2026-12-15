"""Lo que dice el XML de un CFDI, listo para su representación impresa.

El PDF que arma la Bóveda sale solo del XML: emisor, receptor, conceptos,
impuestos, totales, complementos de pago y de nómina, timbre y código QR,
tal como vienen en el comprobante. Nada se toma de Odoo (ni la empresa, ni
el proveedor, ni la factura ligada): un CFDI recibido lo emitió el
proveedor, y su representación impresa debe decir lo que él timbró.

Las cifras se muestran con sus dígitos y decimales del XML; solo se les
agregan las comas de los miles. Los códigos del SAT van con su descripción
cuando es de un catálogo corto (régimen, uso, forma y método de pago...);
los de catálogos enormes (producto, unidad) van tal cual.

Funciones puras, sin entorno: las prueba test_pdf sin generar el PDF.
"""
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from .cfdi_document import _local

# El texto que la Resolución Miscelánea pide en toda representación impresa.
LEYENDA_REPRESENTACION = "Este documento es una representación impresa de un CFDI"

URL_VERIFICACION_SAT = 'https://verificacfdi.facturaelectronica.sat.gob.mx/default.aspx'

TITULO_POR_TIPO = {
    'I': "Factura",
    'E': "Nota de crédito",
    'T': "Traslado",
    'N': "Recibo de nómina",
    'P': "Recibo electrónico de pago",
    # CFDI 3.2
    'ingreso': "Factura",
    'egreso': "Nota de crédito",
    'traslado': "Traslado",
}

TIPO_DE_COMPROBANTE = {
    'I': "Ingreso",
    'E': "Egreso",
    'T': "Traslado",
    'N': "Nómina",
    'P': "Pago",
    # CFDI 3.2
    'ingreso': "Ingreso",
    'egreso': "Egreso",
    'traslado': "Traslado",
}

METODO_DE_PAGO = {
    'PUE': "Pago en una sola exhibición",
    'PPD': "Pago en parcialidades o diferido",
}

FORMA_DE_PAGO = {
    '01': "Efectivo",
    '02': "Cheque nominativo",
    '03': "Transferencia electrónica de fondos",
    '04': "Tarjeta de crédito",
    '05': "Monedero electrónico",
    '06': "Dinero electrónico",
    '08': "Vales de despensa",
    '12': "Dación en pago",
    '13': "Pago por subrogación",
    '14': "Pago por consignación",
    '15': "Condonación",
    '17': "Compensación",
    '23': "Novación",
    '24': "Confusión",
    '25': "Remisión de deuda",
    '26': "Prescripción o caducidad",
    '27': "A satisfacción del acreedor",
    '28': "Tarjeta de débito",
    '29': "Tarjeta de servicios",
    '30': "Aplicación de anticipos",
    '31': "Intermediario pagos",
    '99': "Por definir",
}

REGIMEN_FISCAL = {
    '601': "General de Ley Personas Morales",
    '603': "Personas Morales con Fines no Lucrativos",
    '605': "Sueldos y Salarios e Ingresos Asimilados a Salarios",
    '606': "Arrendamiento",
    '607': "Régimen de Enajenación o Adquisición de Bienes",
    '608': "Demás ingresos",
    '609': "Consolidación",
    '610': "Residentes en el Extranjero sin Establecimiento Permanente en México",
    '611': "Ingresos por Dividendos (socios y accionistas)",
    '612': "Personas Físicas con Actividades Empresariales y Profesionales",
    '614': "Ingresos por intereses",
    '615': "Régimen de los ingresos por obtención de premios",
    '616': "Sin obligaciones fiscales",
    '620': "Sociedades Cooperativas de Producción que optan por diferir sus ingresos",
    '621': "Incorporación Fiscal",
    '622': "Actividades Agrícolas, Ganaderas, Silvícolas y Pesqueras",
    '623': "Opcional para Grupos de Sociedades",
    '624': "Coordinados",
    '625': "Actividades Empresariales con ingresos a través de Plataformas Tecnológicas",
    '626': "Régimen Simplificado de Confianza",
    '628': "Hidrocarburos",
    '629': "De los Regímenes Fiscales Preferentes y de las Empresas Multinacionales",
    '630': "Enajenación de acciones en bolsa de valores",
}

USO_CFDI = {
    'G01': "Adquisición de mercancías",
    'G02': "Devoluciones, descuentos o bonificaciones",
    'G03': "Gastos en general",
    'I01': "Construcciones",
    'I02': "Mobiliario y equipo de oficina por inversiones",
    'I03': "Equipo de transporte",
    'I04': "Equipo de cómputo y accesorios",
    'I05': "Dados, troqueles, moldes, matrices y herramental",
    'I06': "Comunicaciones telefónicas",
    'I07': "Comunicaciones satelitales",
    'I08': "Otra maquinaria y equipo",
    'D01': "Honorarios médicos, dentales y gastos hospitalarios",
    'D02': "Gastos médicos por incapacidad o discapacidad",
    'D03': "Gastos funerales",
    'D04': "Donativos",
    'D05': "Intereses reales efectivamente pagados por créditos hipotecarios (casa habitación)",
    'D06': "Aportaciones voluntarias al SAR",
    'D07': "Primas por seguros de gastos médicos",
    'D08': "Gastos de transportación escolar obligatoria",
    'D09': "Depósitos en cuentas para el ahorro, primas que tengan como base planes de pensiones",
    'D10': "Pagos por servicios educativos (colegiaturas)",
    'S01': "Sin efectos fiscales",
    'CP01': "Pagos",
    'CN01': "Nómina",
    'P01': "Por definir",
}

TIPO_DE_RELACION = {
    '01': "Nota de crédito de los documentos relacionados",
    '02': "Nota de débito de los documentos relacionados",
    '03': "Devolución de mercancía sobre facturas o traslados previos",
    '04': "Sustitución de los CFDI previos",
    '05': "Traslados de mercancías facturados previamente",
    '06': "Factura generada por los traslados previos",
    '07': "CFDI por aplicación de anticipo",
}

OBJETO_DE_IMPUESTO = {
    '01': "No objeto de impuesto",
    '02': "Sí objeto de impuesto",
    '03': "Sí objeto del impuesto y no obligado al desglose",
    '04': "Sí objeto del impuesto y no causa impuesto",
    '05': "Sí objeto del impuesto, IVA crédito PODEBI",
    '06': "Sí objeto del IVA, no traslado IVA",
    '07': "No traslado del IVA, sí desglose IEPS",
    '08': "No traslado del IVA, no desglose IEPS",
}

EXPORTACION = {
    '01': "No aplica",
    '02': "Definitiva con clave A1",
    '03': "Temporal",
    '04': "Definitiva con clave distinta a A1",
}

IMPUESTO = {
    '001': "ISR",
    '002': "IVA",
    '003': "IEPS",
}

TIPO_DE_NOMINA = {
    'O': "Ordinaria",
    'E': "Extraordinaria",
}

PERIODICIDAD_DE_PAGO = {
    '01': "Diario",
    '02': "Semanal",
    '03': "Catorcenal",
    '04': "Quincenal",
    '05': "Mensual",
    '06': "Bimestral",
    '07': "Unidad obra",
    '08': "Comisión",
    '09': "Precio alzado",
    '10': "Decenal",
    '99': "Otra periodicidad",
}

PERIODICIDAD_GLOBAL = {
    '01': "Diario",
    '02': "Semanal",
    '03': "Quincenal",
    '04': "Mensual",
    '05': "Bimestral",
}

# Los totales del complemento de pagos 2.0, en el orden en que se muestran.
TOTALES_DE_PAGOS = [
    ('TotalRetencionesIVA', "Retenciones IVA"),
    ('TotalRetencionesISR', "Retenciones ISR"),
    ('TotalRetencionesIEPS', "Retenciones IEPS"),
    ('TotalTrasladosBaseIVA16', "Base IVA 16%"),
    ('TotalTrasladosImpuestoIVA16', "IVA 16%"),
    ('TotalTrasladosBaseIVA8', "Base IVA 8%"),
    ('TotalTrasladosImpuestoIVA8', "IVA 8%"),
    ('TotalTrasladosBaseIVA0', "Base IVA 0%"),
    ('TotalTrasladosImpuestoIVA0', "IVA 0%"),
    ('TotalTrasladosBaseIVAExento', "Base IVA exento"),
    ('MontoTotalPagos', "Monto total de los pagos"),
]

# Complementos que el PDF ya muestra; de los demás solo se lista el nombre.
COMPLEMENTOS_MOSTRADOS = {'TimbreFiscalDigital', 'Pagos', 'Nomina', 'ImpuestosLocales'}

_ESPACIOS = re.compile(r'\s+')


# ---------------------------------------------------------------------------
# Lectura del XML
# ---------------------------------------------------------------------------

def _attr(nodo, nombre):
    """El atributo `nombre` del nodo, o ''. CFDI 3.2 y el timbre 1.0 los
    escriben con minúscula inicial (total, selloCFD): se prueban las dos."""
    if nodo is None:
        return ''
    valor = nodo.get(nombre)
    if valor is None:
        valor = nodo.get(nombre[:1].lower() + nombre[1:])
    return (valor or '').strip()


def _hijos(nodo, nombre):
    if nodo is None:
        return []
    return [hijo for hijo in nodo if _local(hijo.tag) == nombre]


def _hijo(nodo, nombre):
    return next(iter(_hijos(nodo, nombre)), None)


def _descendiente(nodo, nombre):
    if nodo is None:
        return None
    return next((el for el in nodo.iter() if _local(el.tag) == nombre), None)


def _con_descripcion(codigo, catalogo):
    """«601 - General de Ley Personas Morales», o el código solo si no está
    en el catálogo."""
    if not codigo:
        return ''
    descripcion = catalogo.get(codigo)
    return f"{codigo} - {descripcion}" if descripcion else codigo


def _cifra(texto):
    """La cifra del XML con comas en los miles y sus mismos decimales:
    "1742640.00" → "1,742,640.00", "0.160000" → "0.160000". Lo que no es
    número se deja como viene."""
    texto = (texto or '').strip()
    if not texto:
        return ''
    try:
        Decimal(texto)
    except InvalidOperation:
        return texto
    signo = '-' if texto.startswith('-') else ''
    entero, _punto, decimales = texto.lstrip('+-').partition('.')
    entero = f"{int(entero or '0'):,}"
    return f"{signo}{entero}.{decimales}" if decimales else f"{signo}{entero}"


def _fecha_y_hora(texto):
    """"2026-05-29T14:00:46" → "2026-05-29 14:00:46"."""
    return (texto or '').replace('T', ' ')


def _impuestos(nodo_impuestos, sufijo=''):
    """Traslados y retenciones de un nodo Impuestos (de un concepto, del
    comprobante o, con su sufijo, de un pago: DR y P). Una lista de dicts
    con el tipo («Traslado» o «Retención»), el impuesto con su nombre, el
    factor, la tasa, la base y el importe, en el orden del XML."""
    lineas = []
    if nodo_impuestos is None:
        return lineas
    for grupo in nodo_impuestos:
        etiqueta = _local(grupo.tag)
        if etiqueta == f'Traslados{sufijo}':
            tipo, hijo = "Traslado", f'Traslado{sufijo}'
        elif etiqueta == f'Retenciones{sufijo}':
            tipo, hijo = "Retención", f'Retencion{sufijo}'
        else:
            continue
        for nodo in _hijos(grupo, hijo):
            clave = _attr(nodo, f'Impuesto{sufijo}')
            lineas.append({
                'tipo': tipo,
                'impuesto': IMPUESTO.get(clave, clave),
                'factor': _attr(nodo, f'TipoFactor{sufijo}'),
                'tasa': _attr(nodo, f'TasaOCuota{sufijo}'),
                'base': _cifra(_attr(nodo, f'Base{sufijo}')),
                'importe': _cifra(_attr(nodo, f'Importe{sufijo}')),
            })
    return lineas


def _conceptos(root):
    conceptos = []
    for nodo in _hijos(_hijo(root, 'Conceptos'), 'Concepto'):
        terceros = _hijo(nodo, 'ACuentaTerceros')
        conceptos.append({
            'clave_prod_serv': _attr(nodo, 'ClaveProdServ'),
            'no_identificacion': _attr(nodo, 'NoIdentificacion'),
            'cantidad': _cifra(_attr(nodo, 'Cantidad')),
            'clave_unidad': _attr(nodo, 'ClaveUnidad'),
            'unidad': _attr(nodo, 'Unidad'),
            'descripcion': _attr(nodo, 'Descripcion'),
            'valor_unitario': _cifra(_attr(nodo, 'ValorUnitario')),
            'importe': _cifra(_attr(nodo, 'Importe')),
            'descuento': _cifra(_attr(nodo, 'Descuento')),
            'objeto_imp': _con_descripcion(_attr(nodo, 'ObjetoImp'), OBJETO_DE_IMPUESTO),
            'impuestos': _impuestos(_hijo(nodo, 'Impuestos')),
            'pedimentos': [_attr(info, 'NumeroPedimento')
                           for info in _hijos(nodo, 'InformacionAduanera') if _attr(info, 'NumeroPedimento')],
            'cuenta_predial': ', '.join(_attr(cuenta, 'Numero') for cuenta in _hijos(nodo, 'CuentaPredial')),
            'a_cuenta_de_terceros': (
                f"{_attr(terceros, 'NombreACuentaTerceros')} ({_attr(terceros, 'RfcACuentaTerceros')})"
                if terceros is not None else ''),
        })
    return conceptos


def _impuestos_locales(complemento):
    """El complemento de impuestos locales (ISH, cinco al millar...): suman
    al total del comprobante, así que van con los totales."""
    nodo = _hijo(complemento, 'ImpuestosLocales')
    if nodo is None:
        return []
    lineas = []
    for retencion in _hijos(nodo, 'RetencionesLocales'):
        lineas.append({
            'tipo': "Retención local",
            'nombre': _attr(retencion, 'ImpLocRetenido'),
            'tasa': _attr(retencion, 'TasadeRetencion'),
            'importe': _cifra(_attr(retencion, 'Importe')),
        })
    for traslado in _hijos(nodo, 'TrasladosLocales'):
        lineas.append({
            'tipo': "Traslado local",
            'nombre': _attr(traslado, 'ImpLocTrasladado'),
            'tasa': _attr(traslado, 'TasadeTraslado'),
            'importe': _cifra(_attr(traslado, 'Importe')),
        })
    return lineas


def _pagos(complemento):
    """El complemento de pagos (1.0 o 2.0): cada pago con sus documentos
    relacionados y sus impuestos, y los totales de 2.0."""
    nodo = _hijo(complemento, 'Pagos')
    if nodo is None:
        return None
    totales = _hijo(nodo, 'Totales')
    pagos = []
    for pago in _hijos(nodo, 'Pago'):
        doctos = []
        for docto in _hijos(pago, 'DoctoRelacionado'):
            doctos.append({
                'id_documento': _attr(docto, 'IdDocumento').upper(),
                'serie_folio': ' '.join(filter(None, (_attr(docto, 'Serie'), _attr(docto, 'Folio')))),
                'moneda': _attr(docto, 'MonedaDR'),
                'equivalencia': _attr(docto, 'EquivalenciaDR') or _attr(docto, 'TipoCambioDR'),
                'parcialidad': _attr(docto, 'NumParcialidad'),
                'saldo_anterior': _cifra(_attr(docto, 'ImpSaldoAnt')),
                'pagado': _cifra(_attr(docto, 'ImpPagado')),
                'saldo_insoluto': _cifra(_attr(docto, 'ImpSaldoInsoluto')),
                'objeto_imp': _attr(docto, 'ObjetoImpDR'),
                'metodo_de_pago': _attr(docto, 'MetodoDePagoDR'),
                'impuestos': _impuestos(_hijo(docto, 'ImpuestosDR'), 'DR'),
            })
        pagos.append({
            'fecha': _fecha_y_hora(_attr(pago, 'FechaPago')),
            'forma': _con_descripcion(_attr(pago, 'FormaDePagoP'), FORMA_DE_PAGO),
            'moneda': _attr(pago, 'MonedaP'),
            'tipo_cambio': _attr(pago, 'TipoCambioP'),
            'monto': _cifra(_attr(pago, 'Monto')),
            'num_operacion': _attr(pago, 'NumOperacion'),
            'cuenta_ordenante': ' '.join(filter(None, (
                _attr(pago, 'RfcEmisorCtaOrd'), _attr(pago, 'NomBancoOrdExt'), _attr(pago, 'CtaOrdenante')))),
            'cuenta_beneficiaria': ' '.join(filter(None, (
                _attr(pago, 'RfcEmisorCtaBen'), _attr(pago, 'CtaBeneficiario')))),
            'doctos': doctos,
            'impuestos': _impuestos(_hijo(pago, 'ImpuestosP'), 'P'),
        })
    return {
        'version': _attr(nodo, 'Version'),
        'totales': [(etiqueta, _cifra(_attr(totales, atributo)))
                    for atributo, etiqueta in TOTALES_DE_PAGOS if _attr(totales, atributo)],
        'pagos': pagos,
    }


def _nominas(complemento):
    """Cada nodo Nomina del complemento (un recibo puede traer ordinaria y
    extraordinaria). Solo atributos de los hijos de Nomina: nomina12:Receptor
    y cfdi:Receptor tienen el mismo nombre local."""
    nominas = []
    for nomina in _hijos(complemento, 'Nomina'):
        emisor = _hijo(nomina, 'Emisor')
        receptor = _hijo(nomina, 'Receptor')
        percepciones = _hijo(nomina, 'Percepciones')
        deducciones = _hijo(nomina, 'Deducciones')
        otros_pagos = _hijo(nomina, 'OtrosPagos')
        nominas.append({
            'version': _attr(nomina, 'Version'),
            'tipo': _con_descripcion(_attr(nomina, 'TipoNomina'), TIPO_DE_NOMINA),
            'fecha_pago': _attr(nomina, 'FechaPago'),
            'fecha_inicial': _attr(nomina, 'FechaInicialPago'),
            'fecha_final': _attr(nomina, 'FechaFinalPago'),
            'dias_pagados': _attr(nomina, 'NumDiasPagados'),
            'total_percepciones': _cifra(_attr(nomina, 'TotalPercepciones')),
            'total_deducciones': _cifra(_attr(nomina, 'TotalDeducciones')),
            'total_otros_pagos': _cifra(_attr(nomina, 'TotalOtrosPagos')),
            'registro_patronal': _attr(emisor, 'RegistroPatronal'),
            'curp_patron': _attr(emisor, 'Curp'),
            'empleado': [(etiqueta, valor) for etiqueta, valor in (
                ("CURP", _attr(receptor, 'Curp')),
                ("Número de seguridad social", _attr(receptor, 'NumSeguridadSocial')),
                ("Número de empleado", _attr(receptor, 'NumEmpleado')),
                ("Departamento", _attr(receptor, 'Departamento')),
                ("Puesto", _attr(receptor, 'Puesto')),
                ("Inicio de la relación laboral", _attr(receptor, 'FechaInicioRelLaboral')),
                ("Antigüedad", _attr(receptor, 'Antigüedad')),
                ("Tipo de contrato", _attr(receptor, 'TipoContrato')),
                ("Tipo de jornada", _attr(receptor, 'TipoJornada')),
                ("Tipo de régimen", _attr(receptor, 'TipoRegimen')),
                ("Sindicalizado", _attr(receptor, 'Sindicalizado')),
                ("Riesgo del puesto", _attr(receptor, 'RiesgoPuesto')),
                ("Periodicidad de pago",
                 _con_descripcion(_attr(receptor, 'PeriodicidadPago'), PERIODICIDAD_DE_PAGO)),
                ("Salario base de cotización", _cifra(_attr(receptor, 'SalarioBaseCotApor'))),
                ("Salario diario integrado", _cifra(_attr(receptor, 'SalarioDiarioIntegrado'))),
                ("Banco", _attr(receptor, 'Banco')),
                ("Cuenta bancaria", _attr(receptor, 'CuentaBancaria')),
                ("Entidad federativa", _attr(receptor, 'ClaveEntFed')),
            ) if valor],
            'percepciones': [{
                'tipo': _attr(nodo, 'TipoPercepcion'),
                'clave': _attr(nodo, 'Clave'),
                'concepto': _attr(nodo, 'Concepto'),
                'gravado': _cifra(_attr(nodo, 'ImporteGravado')),
                'exento': _cifra(_attr(nodo, 'ImporteExento')),
            } for nodo in _hijos(percepciones, 'Percepcion')],
            'total_gravado': _cifra(_attr(percepciones, 'TotalGravado')),
            'total_exento': _cifra(_attr(percepciones, 'TotalExento')),
            'deducciones': [{
                'tipo': _attr(nodo, 'TipoDeduccion'),
                'clave': _attr(nodo, 'Clave'),
                'concepto': _attr(nodo, 'Concepto'),
                'importe': _cifra(_attr(nodo, 'Importe')),
            } for nodo in _hijos(deducciones, 'Deduccion')],
            'otros_pagos': [{
                'tipo': _attr(nodo, 'TipoOtroPago'),
                'clave': _attr(nodo, 'Clave'),
                'concepto': _attr(nodo, 'Concepto'),
                'importe': _cifra(_attr(nodo, 'Importe')),
                'subsidio_causado': _cifra(_attr(_hijo(nodo, 'SubsidioAlEmpleo'), 'SubsidioCausado')),
            } for nodo in _hijos(otros_pagos, 'OtroPago')],
            'incapacidades': [{
                'dias': _attr(nodo, 'DiasIncapacidad'),
                'tipo': _attr(nodo, 'TipoIncapacidad'),
                'importe': _cifra(_attr(nodo, 'ImporteMonetario')),
            } for nodo in _hijos(_hijo(nomina, 'Incapacidades'), 'Incapacidad')],
        })
    return nominas


def _cadena_del_timbre(tfd):
    """Cadena original del complemento de certificación digital del SAT,
    como la arma el XSLT del SAT: versión, UUID, fecha de timbrado, RFC del
    PAC, leyenda (si la hay), sello del CFDI y certificado del SAT (1.1); el
    timbre 1.0 no lleva RFC del PAC ni leyenda."""
    version = _attr(tfd, 'Version')
    if version == '1.0':
        partes = [version, _attr(tfd, 'UUID'), _attr(tfd, 'FechaTimbrado'),
                  _attr(tfd, 'SelloCFD'), _attr(tfd, 'NoCertificadoSAT')]
    else:
        partes = [version, _attr(tfd, 'UUID'), _attr(tfd, 'FechaTimbrado'), _attr(tfd, 'RfcProvCertif'),
                  _attr(tfd, 'Leyenda'), _attr(tfd, 'SelloCFD'), _attr(tfd, 'NoCertificadoSAT')]
    return '||' + '|'.join(_ESPACIOS.sub(' ', parte) for parte in partes if parte) + '||'


def _url_de_verificacion(uuid, rfc_emisor, rfc_receptor, total, sello):
    """El contenido del código QR (Anexo 20): la consulta pública del SAT con
    el folio fiscal, los RFC, el total como viene en el XML y los últimos 8
    caracteres del sello. Los RFC se codifican (los hay con & o Ñ); el sello
    va tal cual, como lo pide el SAT y lo hace Odoo."""
    return (f"{URL_VERIFICACION_SAT}?id={uuid}&re={quote(rfc_emisor, safe='')}"
            f"&rr={quote(rfc_receptor, safe='')}&tt={total}&fe={sello[-8:]}")


def _total_con_letra(total, moneda):
    """«MIL CIENTO SESENTA PESOS 00/100 M.N.». Vacío si no se puede: el SAT
    no lo exige y num2words es opcional en Odoo."""
    try:
        from num2words import num2words  # noqa: PLC0415
        cantidad = Decimal(total)
    except (ImportError, InvalidOperation):
        return ''
    if cantidad <= 0:
        return ''
    entero = int(cantidad)
    centavos = int((cantidad - entero) * 100)
    try:
        letras = num2words(entero, lang='es').upper()
    except (NotImplementedError, OverflowError):
        return ''
    if moneda in ('MXN', ''):
        return f"{letras} PESOS {centavos:02d}/100 M.N."
    return f"{letras} {centavos:02d}/100 {moneda}"


def datos_para_pdf(root):
    """Todo lo que muestra el PDF, leído de la raíz del XML. Lanza ValueError
    si no es un CFDI timbrado: sin timbre no hay folio fiscal ni sellos que
    mostrar."""
    if _local(root.tag) != 'Comprobante':
        raise ValueError("El XML no es un CFDI: no tiene el nodo Comprobante.")
    complemento = _hijo(root, 'Complemento')
    tfd = _descendiente(root, 'TimbreFiscalDigital')
    if tfd is None or not _attr(tfd, 'UUID'):
        raise ValueError("El CFDI no tiene Timbre Fiscal Digital.")
    emisor = _hijo(root, 'Emisor')
    receptor = _hijo(root, 'Receptor')
    tipo = _attr(root, 'TipoDeComprobante')
    # Como viene en el timbre: hay PAC que lo timbran en minúsculas.
    uuid = _attr(tfd, 'UUID')
    moneda = _attr(root, 'Moneda')
    impuestos = _hijo(root, 'Impuestos')
    informacion_global = _hijo(root, 'InformacionGlobal')
    sello = _attr(root, 'Sello') or _attr(tfd, 'SelloCFD')
    otros_complementos = []
    if complemento is not None:
        otros_complementos = sorted({_local(nodo.tag) for nodo in complemento} - COMPLEMENTOS_MOSTRADOS - {''})
    return {
        'version': _attr(root, 'Version'),
        'tipo': tipo,
        'titulo': TITULO_POR_TIPO.get(tipo, "Comprobante fiscal digital"),
        'tipo_de_comprobante': _con_descripcion(tipo, TIPO_DE_COMPROBANTE),
        'serie': _attr(root, 'Serie'),
        'folio': _attr(root, 'Folio'),
        'fecha': _fecha_y_hora(_attr(root, 'Fecha')),
        'lugar_expedicion': _attr(root, 'LugarExpedicion'),
        'forma_pago': _con_descripcion(_attr(root, 'FormaPago') or _attr(root, 'FormaDePago'), FORMA_DE_PAGO),
        'metodo_pago': _con_descripcion(_attr(root, 'MetodoPago') or _attr(root, 'MetodoDePago'), METODO_DE_PAGO),
        'condiciones_de_pago': _attr(root, 'CondicionesDePago'),
        'moneda': moneda,
        'tipo_cambio': _attr(root, 'TipoCambio'),
        'exportacion': _con_descripcion(_attr(root, 'Exportacion'), EXPORTACION),
        'confirmacion': _attr(root, 'Confirmacion'),
        'subtotal': _cifra(_attr(root, 'SubTotal')),
        'descuento': _cifra(_attr(root, 'Descuento')),
        'total': _cifra(_attr(root, 'Total')),
        'total_con_letra': _total_con_letra(_attr(root, 'Total'), moneda) if tipo != 'P' else '',
        'no_certificado': _attr(root, 'NoCertificado'),
        'sello': sello,
        'emisor': {
            'rfc': _attr(emisor, 'Rfc'),
            'nombre': _attr(emisor, 'Nombre'),
            'regimen': _con_descripcion(_attr(emisor, 'RegimenFiscal'), REGIMEN_FISCAL),
        },
        'receptor': {
            'rfc': _attr(receptor, 'Rfc'),
            'nombre': _attr(receptor, 'Nombre'),
            'domicilio_fiscal': _attr(receptor, 'DomicilioFiscalReceptor'),
            'regimen': _con_descripcion(_attr(receptor, 'RegimenFiscalReceptor'), REGIMEN_FISCAL),
            'uso_cfdi': _con_descripcion(_attr(receptor, 'UsoCFDI'), USO_CFDI),
            'residencia_fiscal': _attr(receptor, 'ResidenciaFiscal'),
            'num_reg_id_trib': _attr(receptor, 'NumRegIdTrib'),
        },
        'informacion_global': informacion_global is not None and {
            'periodicidad': _con_descripcion(_attr(informacion_global, 'Periodicidad'), PERIODICIDAD_GLOBAL),
            'meses': _attr(informacion_global, 'Meses'),
            'anio': _attr(informacion_global, 'Año'),
        },
        'relacionados': [{
            'tipo_relacion': _con_descripcion(_attr(grupo, 'TipoRelacion'), TIPO_DE_RELACION),
            'uuids': [_attr(nodo, 'UUID').upper() for nodo in _hijos(grupo, 'CfdiRelacionado')],
        } for grupo in _hijos(root, 'CfdiRelacionados')],
        'conceptos': _conceptos(root),
        'impuestos': _impuestos(impuestos),
        'total_trasladados': _cifra(_attr(impuestos, 'TotalImpuestosTrasladados')),
        'total_retenidos': _cifra(_attr(impuestos, 'TotalImpuestosRetenidos')),
        'impuestos_locales': _impuestos_locales(complemento),
        'pagos': _pagos(complemento),
        'nominas': _nominas(complemento),
        'otros_complementos': otros_complementos,
        'timbre': {
            'uuid': uuid,
            'version': _attr(tfd, 'Version'),
            'fecha_timbrado': _fecha_y_hora(_attr(tfd, 'FechaTimbrado')),
            'rfc_prov_certif': _attr(tfd, 'RfcProvCertif'),
            'no_certificado_sat': _attr(tfd, 'NoCertificadoSAT'),
            'sello_cfd': _attr(tfd, 'SelloCFD'),
            'sello_sat': _attr(tfd, 'SelloSAT'),
            'leyenda': _attr(tfd, 'Leyenda'),
        },
        'cadena_original_timbre': _cadena_del_timbre(tfd),
        'url_verificacion': _url_de_verificacion(
            uuid, _attr(emisor, 'Rfc'), _attr(receptor, 'Rfc'), _attr(root, 'Total'), sello),
        'leyenda': LEYENDA_REPRESENTACION,
    }
