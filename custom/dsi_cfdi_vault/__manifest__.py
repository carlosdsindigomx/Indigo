{
    'name': "Bóveda CFDI",
    'summary': "Repositorio de CFDI independiente de la contabilidad, con conciliación automática por UUID",
    'description': """
Bóveda CFDI
===========
Guarda todo CFDI recibido o emitido, esté o no contabilizado. Permite:

- Importar XML/ZIP de CFDI manualmente, con deduplicación por UUID, y el PDF del emisor junto con su XML.
- Conciliación automática contra facturas (account.move) por UUID.
- Pantalla de CFDI que abre en los pendientes de conciliar, agrupados por mes del comprobante (el
  más reciente arriba), con filtros por estado de conciliación, tipo de comprobante y Emitidos /
  Recibidos.
- Tableros de discrepancias: CFDI sin factura (agrupados por clientes, proveedores y empleados), facturas
  sin CFDI (agrupadas y con filtros de emitidas y recibidas), CFDI cancelados que siguen contabilizados, proveedores
  en la lista 69-B del SAT.
- Facturas sin CFDI solo del periodo de la Bóveda, por empresa y para emitidas y recibidas: desde el
  «Traer desde» de la descarga del SAT o, sin descarga, desde el CFDI más antiguo; con el parámetro
  opcional dsi_cfdi_vault.facturas_sin_cfdi_desde (AAAA-MM-DD), desde esa fecha.
- Discrepancias guardadas con historial y marca de revisado (Discrepancias › Por revisar): la vista
  general, con un registro por cada renglón de los submenús de Discrepancias, agrupados por tipo en el
  orden del menú, más los avisos al convertir un CFDI en factura y el estatus SAT distinto entre la
  Bóveda y Odoo. Se mantienen al día al importar, vincular, publicar o cancelar, y en la revisión
  diaria. Las que dejan de aparecer se resuelven solas.
- Pagos (REP) ligados a las facturas que pagan: un renglón por documento relacionado (parcialidad,
  pagado, saldo insoluto), copia del XML en cada factura y, en las compras, el REP en su pestaña CFDI
  como «Pago recibido». Los de facturas que no están en Odoo, en su propia lista.
- Pagos (REP) recibidos ligados a su pago de Odoo, documento relacionado por documento relacionado:
  el pago (o el movimiento del banco conciliado directo) que aplicó el mismo importe a la factura,
  con copia del XML en el pago y su pestaña «Complementos de pago (REP)». Los casos ambiguos quedan
  «Por elegir» para el contador, en su propia lista. El REP con todos sus documentos relacionados
  ligados queda «Vinculado automáticamente» (con el asiento del pago si es uno solo). En el REP, la
  fila de un documento relacionado ligado abre su pago, y la de uno cuya factura está en Odoo sin
  pago, una ventana con «Crear pago»: el pago sale con el importe, la fecha y la forma de pago del
  REP y queda ligado al crearlo.
- Discrepancia «Compra PPD pagada sin REP»: una por cada pago aplicado a una compra PPD sin su REP
  ligado, desde el día 6 del mes siguiente al pago (o a su movimiento del banco, si se conoce y es
  posterior; hora de México). Fecha de corte opcional con el parámetro
  dsi_cfdi_vault.ppd_sin_rep_desde (AAAA-MM-DD).
- Nómina: «Relacionar con póliza» (Acciones en la lista de CFDI) busca la póliza por fecha de pago,
  periodo y neto, liga los CFDI de nómina seleccionados y deja una copia de cada XML en la póliza.
- «Estado bóveda» en las facturas de clientes y proveedores, con los filtros «Diferencia SAT / bóveda»,
  «Discrepancia de estatus sin revisar» y «Cancelado en bóveda». Una compra cancelada en el SAT
  queda por revisar; el asiento no se toca.
- PDF de cada CFDI en el clip de adjuntos y en el campo PDF, aunque haya llegado solo el XML (la
  descarga masiva del SAT): la Bóveda lo arma desde el XML (emisor, receptor, conceptos, impuestos,
  totales, tipo de cambio, complementos de pago y de nómina, sellos y código QR del SAT) en segundo
  plano al llegar, o al abrirlo. Si llega el PDF original del emisor (Importar CFDI con el XML y su
  PDF, o adjunto en el clip), se queda ese y no se genera otro. Cancelado en el SAT, el PDF generado
  lleva la marca de agua «CANCELADO ANTE EL SAT». Al convertir o ligar el CFDI con una factura, la
  póliza de su nómina o el asiento de su pago, el PDF se copia ahí con el XML. «Descargar PDF (ZIP)»
  en Acciones de la lista, con tope por descarga (parámetro dsi_cfdi_vault.pdf_zip_limite, 100).
- Verificación de estatus (vigente/cancelado) bajo demanda y automática (cron) contra el servicio público del SAT.
- Cruce contra la lista 69-B (EFOS): botón «Actualizar listas del SAT» en la lista, carga manual de
  CSV o refresco automático semanal.
- Configuración inicial (Bóveda CFDI › Configuración inicial): empresa, RFC, licencia y lista 69-B
  paso por paso, con el botón que resuelve cada uno. Se abre sola al instalar desde Aplicaciones.
- Conciliación en cascada de 4 niveles: UUID exacto, RFC+total+fecha, sugerencias con score,
  y cola de asignación manual.
""",
    'version': '19.0.0.6.1',
    'category': 'Accounting/Localizations',
    'author': "DS Indigo",
    'license': 'OPL-1',
    'depends': ['account', 'l10n_mx_edi', 'mail', 'dsi_license_client'],
    'data': [
        'security/cfdi_vault_security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron.xml',
        'data/cfdi_efos_recompute.xml',
        'data/cfdi_payment_amounts.xml',
        'data/cfdi_payment_lines.xml',
        'data/cfdi_nomina.xml',
        'data/cfdi_pdf.xml',
        'report/cfdi_pdf_report.xml',
        'views/cfdi_inconsistency_views.xml',
        'views/cfdi_payment_line_views.xml',
        'views/cfdi_document_views.xml',
        'views/cfdi_efos_views.xml',
        'views/cfdi_efos_check_wizard_views.xml',
        'views/cfdi_document_type_views.xml',
        'views/cfdi_import_wizard_views.xml',
        'views/cfdi_match_suggestion_wizard_views.xml',
        'views/cfdi_nomina_poliza_wizard_views.xml',
        'views/account_move_views.xml',
        'views/rep_pago_views.xml',
        'views/cfdi_to_bill_actions.xml',
        'views/cfdi_pdf_actions.xml',
        'views/cfdi_vault_setup_wizard_views.xml',
        'data/cfdi_vault_setup_todo.xml',
        'views/cfdi_vault_menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'dsi_cfdi_vault/static/src/**/*',
        ],
        'web.report_assets_common': [
            'dsi_cfdi_vault/static/report/cfdi_pdf.scss',
        ],
    },
    'installable': True,
    'application': True,
}
