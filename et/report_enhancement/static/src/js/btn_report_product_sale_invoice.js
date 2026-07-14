odoo.define('report_enhancement.btn_report_product_sale_invoice', function (require) {
    "use strict";

    var ListController = require('web.ListController');
    var core = require('web.core');

    var _t = core._t;

    ListController.include({
        events: _.extend({}, ListController.prototype.events, {
            'click .o_change_partner': '_onChangePartner',
        }),

        renderButtons: function ($node) {
            this._super.apply(this, arguments);
            this._reportUpdateSelectedButtons();
        },

        _onSelectionChanged: function () {
            this._super.apply(this, arguments);
            this._reportUpdateSelectedButtons();
        },

        _reportUpdateSelectedButtons: function () {
            if (!this.$buttons || this.modelName !== 'report.product.sale.invoice') {
                return;
            }
            this.$buttons
                .find('.o_report_selected_button');
        },

        _onChangePartner: function (ev) {
            return this.do_action(
                'report_enhancement.action_report_product_sale_invoice_wizard'
            );
        },
    });

});