from . import cfdi_document
from . import cfdi_efos_entry
from . import cfdi_inconsistency
from . import account_move
from . import periodo_boveda
from . import cfdi_conceptos
from . import cfdi_to_bill
from . import cfdi_payment_line
from . import rep_pagos
# Después de rep_pagos y antes de ppd_sin_rep: sus detectores van después
# de la liga de los REP con sus pagos, y las compras PPD sin REP, al final.
from . import listas_del_menu
from . import ppd_sin_rep
from . import cfdi_nomina
from . import cfdi_pdf
from . import l10n_mx_edi_document
from . import res_partner
from . import ir_attachment
from . import dsi_license_client_state
