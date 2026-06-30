from odoo import models, fields, api
from odoo.exceptions import UserError


class AccountInvoiceBlockConfig(models.Model):
    _name = 'account.invoice.block.config'
    _description = 'Panel de Bloqueo de Facturación'
    _rec_name = 'name'

    name = fields.Char(
        string='Nombre',
        default='Configuración de Bloqueo de Facturación',
        required=True,
        readonly=True,
    )

    block_normal_invoice = fields.Boolean(
        string='Facturación normal',
    )

    block_electronic_invoice = fields.Boolean(
        string='Facturación electrónica',
    )

    block_export_invoice = fields.Boolean(
        string='Facturación exportación',
    )

    is_locked = fields.Boolean(
        string='Bloqueado',
        readonly=True,
        default=False,
    )

    locked_by_id = fields.Many2one(
        'res.users',
        string='Bloqueado por',
        readonly=True,
    )

    locked_date = fields.Datetime(
        string='Fecha de bloqueo',
        readonly=True,
    )

    @api.model
    def get_config(self):
        """
        Devuelve el único registro de configuración.
        Si no existe, lo crea.
        """
        config = self.search([], limit=1)
        if not config:
            config = self.create({
                'name': 'Configuración de Bloqueo de Facturación',
            })
        return config

    @api.model_create_multi
    def create(self, vals_list):
        if len(vals_list) > 1 or self.search_count([]):
            raise UserError('Solo puede existir un registro de configuración de bloqueo.')
        return super().create(vals_list)

    def unlink(self):
        if self.env.context.get('module_uninstall'):
            return super().unlink()
        raise UserError('No se puede eliminar este registro de configuración.')

    def copy(self, default=None):
        raise UserError('No se puede duplicar este registro de configuración.')

    def action_bloquear(self):
        self.ensure_one()

        if not (
            self.block_normal_invoice
            or self.block_electronic_invoice
            or self.block_export_invoice
        ):
            raise UserError('Debe seleccionar al menos una opción para bloquear.')

        self.write({
            'is_locked': True,
            'locked_by_id': self.env.user.id,
            'locked_date': fields.Datetime.now(),
        })

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Bloqueo aplicado',
                'message': 'La configuración de bloqueo fue guardada correctamente.',
                'type': 'success',
                'sticky': False,
            }
        }

    def action_desbloquear(self):
        self.ensure_one()

        self.write({
            'is_locked': False,
            'locked_by_id': False,
            'locked_date': False,
        })

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Bloqueo quitado',
                'message': 'La facturación fue desbloqueada.',
                'type': 'success',
                'sticky': False,
            }
        }

    def is_invoice_type_blocked(self, invoice_type):
        """
        Helper para usar desde otros métodos.

        invoice_type:
            normal
            electronic
            export
        """
        config = self.get_config()

        if not config.is_locked:
            return False

        if invoice_type == 'normal':
            return config.block_normal_invoice

        if invoice_type == 'electronic':
            return config.block_electronic_invoice

        if invoice_type == 'export':
            return config.block_export_invoice

        return False