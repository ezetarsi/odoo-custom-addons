odoo.define('it_inside_enhancement.catalog_overview', function (require) {
"use strict";

/**
 * Panorama del catálogo: qué hay de cada cosa, arriba del tablero.
 *
 * Las cifras las calcula it.catalog.get_overview_data() en Python. Si algo
 * falla se traga el error y queda el kanban normal: un panel roto no puede
 * dejar al técnico sin catálogo.
 *
 * Nota sobre OWL: en Odoo 15 la capa de vistas todavía es JS legacy — los
 * componentes OWL recién reemplazan a las vistas en la 16. Esto usa la API
 * que la versión soporta; el resultado en pantalla es el mismo.
 */

var KanbanController = require('web.KanbanController');
var KanbanView = require('web.KanbanView');
var viewRegistry = require('web.view_registry');
var core = require('web.core');

var QWeb = core.qweb;

var ItCatalogOverviewController = KanbanController.extend({
    events: _.extend({}, KanbanController.prototype.events, {
        'click .o_it_type_card[data-type]': '_onTypeClicked',
        'click .o_it_shortage[data-id]': '_onShortageClicked',
        'click .o_it_overview_all': '_onShowAllClicked',
    }),

    /**
     * @override
     */
    start: function () {
        var self = this;
        return this._super.apply(this, arguments).then(function () {
            self.$overview = $('<div class="o_it_overview"/>');
            self.$('.o_kanban_view').before(self.$overview);
            return self._refreshOverview();
        });
    },

    /**
     * @override
     */
    update: function () {
        var self = this;
        return this._super.apply(this, arguments).then(function () {
            return self._refreshOverview();
        });
    },

    //----------------------------------------------------------------------
    // Private
    //----------------------------------------------------------------------

    _refreshOverview: function () {
        var self = this;

        if (!this.$overview) {
            return Promise.resolve();
        }

        return this._rpc({
            model: 'it.catalog',
            method: 'get_overview_data',
            args: [],
        }).then(function (data) {
            try {
                self.$overview.html(QWeb.render(
                    'it_inside_enhancement.CatalogOverview', { data: data }
                ));
            } catch (error) {
                self.$overview.empty();
                console.warn('No se pudo pintar el panorama del catálogo:', error);
            }
        }).guardedCatch(function (error) {
            self.$overview.empty();
            console.warn('No se pudieron traer las cifras del catálogo:', error);
        });
    },

    _onTypeClicked: function (event) {
        var type = $(event.currentTarget).data('type');
        this.update({ domain: [['type', '=', type]] }, { reload: true });
    },

    _onShowAllClicked: function () {
        this.update({ domain: [] }, { reload: true });
    },

    _onShortageClicked: function (event) {
        this.trigger_up('switch_view', {
            view_type: 'form',
            res_id: $(event.currentTarget).data('id'),
            model: 'it.catalog',
        });
    },
});

var ItCatalogOverviewView = KanbanView.extend({
    config: _.extend({}, KanbanView.prototype.config, {
        Controller: ItCatalogOverviewController,
    }),
});

viewRegistry.add('it_catalog_overview', ItCatalogOverviewView);

return {
    Controller: ItCatalogOverviewController,
    View: ItCatalogOverviewView,
};

});
