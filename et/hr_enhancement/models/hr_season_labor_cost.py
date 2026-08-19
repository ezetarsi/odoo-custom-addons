from odoo import models, fields, api
from odoo.exceptions import ValidationError, UserError

class HrSeasonLaborCost(models.Model):
    _name = 'hr.season.labor.cost'
    _description = 'Costo Laboral por Temporada'
    _inherit = ['mail.thread', 'mail.activity.mixin'] 
    _rec_name = 'name'

    name = fields.Char('Temporada', required=True, tracking=True)
    date_start = fields.Date('Inicio Temporada', required=True, tracking=True)
    date_end = fields.Date('Fin Temporada', required=True, tracking=True)

    hour_cost_normal = fields.Monetary('Costo Hora Normal', currency_field='currency_id', required=True, tracking=True)
    hour_cost_night = fields.Monetary('Costo Hora Nocturna', currency_field='currency_id', required=True, tracking=True)
    hour_cost_extra = fields.Monetary('Costo Hora Extra', currency_field='currency_id', required=True, tracking=True)
    hour_cost_holiday = fields.Monetary('Costo Hora Feriado', currency_field='currency_id', required=True, tracking=True)

    currency_id = fields.Many2one('res.currency', string="Moneda", required=True, default=lambda self: self.env.company.currency_id.id)
    user_id = fields.Many2one('res.users', string='Usuario Creador', default=lambda self: self.env.user, readonly=True, tracking=True)
    state = fields.Selection([
        ('active', 'Activo'),
        ('inactive', 'Inactivo')
    ], string="Estado", default="inactive", required=True, tracking=True)

    COST_FIELDS = [
        'hour_cost_normal', 'hour_cost_night', 'hour_cost_extra', 'hour_cost_holiday',
    ]

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        # En create `self` está vacío, así que el "desactivar las demás" hay
        # que hacerlo con los registros ya creados en la mano.
        records._deactivate_other_seasons()
        return records

    def write(self, vals):
        # Validar montos (antes solo se validaba en write, no en create)
        for field in self.COST_FIELDS:
            if field in vals and vals[field] is not None and vals[field] <= 0:
                raise ValidationError("Los montos de Costo de Hora deben ser mayores a 0")

        res = super().write(vals)

        if vals.get('state') == 'active':
            self._deactivate_other_seasons()

        return res

    def _deactivate_other_seasons(self):
        """Solo puede haber una temporada activa a la vez."""
        active = self.filtered(lambda s: s.state == 'active')

        if not active:
            return

        self.search([
            ('state', '=', 'active'),
            ('id', 'not in', active.ids),
        ]).write({'state': 'inactive'})

    @api.constrains('date_start', 'date_end')
    def _check_dates(self):
        for season in self:
            if season.date_start and season.date_end and season.date_start > season.date_end:
                raise ValidationError(
                    'El Inicio de Temporada no puede ser posterior al Fin de Temporada.'
                )

    @api.constrains(*COST_FIELDS)
    def _check_costs_positive(self):
        for season in self:
            for field in self.COST_FIELDS:
                if (season[field] or 0.0) <= 0:
                    raise ValidationError(
                        'El campo "%s" debe ser mayor a 0.'
                        % season._fields[field].string
                    )