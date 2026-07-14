odoo.define('report_enhancement.btn_report_product_sale_invoice', function (require) {
        "use strict";

        var ListController = require('web.ListController');
        ListController.include({
            renderButtons: function ($node) {
                this._super.apply(this, arguments);

                if (
                    this.modelName !== 'report.product.sale.invoice' ||
                    !this.$buttons
                ) {
                    return;
                }

                this.$buttons
                    .off(
                        'click.report_product_sale_invoice',
                        '.o_change_partner'
                    )
                    .on(
                        'click.report_product_sale_invoice',
                        '.o_change_partner',
                        this._onChangePartner.bind(this)
                    );
            },

            _onChangePartner: function (ev) {
                ev.preventDefault();
                ev.stopPropagation();

                return this.do_action(
                    'report_enhancement.action_report_product_sale_invoice_wizard'
                );
            },
        });
    }
);