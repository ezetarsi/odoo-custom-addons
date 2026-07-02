# -*- coding: utf-8 e-*-
from odoo import models, fields, _, api
from collections import OrderedDict
from dateutil.relativedelta import relativedelta
from odoo.exceptions import AccessError, UserError, ValidationError
import logging, json
from datetime import date, datetime
from odoo.tools.misc import format_date, format_amount
from odoo.tools.float_utils import float_compare
from calendar import monthrange
from pyafipws.iibb import IIBB
_logger = logging.getLogger(__name__)



class ResPartnerInherit(models.Model):
    _inherit = 'res.partner'
    
    float_split_value = fields.Selection([('4', '4'), ('3', '3')], string='Valor a Dividir Montos', tracking=True, copy= False,
        default='4', help="Indica si se utiliza coma o punto como separador de decimales en los montos de facturas y pagos.")
    float_split_value_percentage = fields.Integer(string='Valor a Dividir Montos Porcentaje', default=0, tracking=True, copy= False,
        help="Indica el valor por el cual se divide el porcentaje de retención o percepción.")