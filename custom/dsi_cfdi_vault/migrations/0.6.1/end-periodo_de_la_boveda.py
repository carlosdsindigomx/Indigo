"""0.6.1: «Factura sin CFDI» cuenta solo las facturas del periodo de la Bóveda.

Con 0.5.0 y 0.6.0 entraban a «Por revisar» todas las facturas publicadas sin
CFDI, también las de años antes de que la Bóveda empezara a traer CFDI. Los
que quedan fuera del periodo y nadie tocó se borran
(_borrar_fuera_del_periodo); los revisados o con mensajes los resuelve la
revisión de discrepancias que programa el -u, con su motivo.

Va al final de la actualización (end-) y no después de cargar el módulo
(post-): el inicio del periodo sale de la descarga del SAT, y
dsi_cfdi_sat_sync se carga después de dsi_cfdi_vault. En post- el periodo
saldría solo de los CFDI. La carpeta va sin la serie («0.6.1»): Odoo le
antepone la de la rama, así que es la misma en 18, 19 y 20.
"""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['dsi.cfdi.inconsistency']._borrar_fuera_del_periodo()
