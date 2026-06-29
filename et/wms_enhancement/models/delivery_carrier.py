from odoo import models, fields, api, _
from odoo.http import request, content_disposition
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from io import BytesIO
from datetime import datetime
from odoo.exceptions import UserError, ValidationError
import logging
import math
import requests
from itertools import groupby
from datetime import timedelta
_logger = logging.getLogger(__name__)

class DeliveryCarrierInherit(models.Model):
    _inherit = "delivery.carrier"

    phone_number = fields.Char(string="Teléfono")
