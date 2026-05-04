odoo.define('report_enhancement.report_sale_order_tbl', function (require) {
    "use strict";

    const ListController = require('web.ListController');
    const _reload = ListController.prototype.reload;

    ListController.include({
        init: function () {
            this._super.apply(this, arguments);
            this.__rdccRefreshing = false;
        },
        reload: function () {
            if (this.modelName !== 'report.sale.order.tbl') {
                return _reload.apply(this, arguments);
            }
            if (this.__rdccRefreshing) {
                return _reload.apply(this, arguments);
            }
            this.__rdccRefreshing = true;

            const args = arguments;
            const self = this;

            return this._rpc({
                model: 'report.sale.order.tbl',
                method: 'action_refresh_sql',
                args: [],
                kwargs: {},
            }).then(function () {
                self.__rdccRefreshing = false;
                return _reload.apply(self, args);
            }, function () {
                self.__rdccRefreshing = false;
                return _reload.apply(self, args);
            });
        },
    });
});
