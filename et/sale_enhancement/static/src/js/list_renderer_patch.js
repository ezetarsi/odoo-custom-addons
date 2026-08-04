odoo.define('sale_enhancement.list_renderer_patch', function (require) {
    "use strict";

    const ListRenderer = require('web.ListRenderer');
    const { patch } = require('web.utils');

    /**
     * Fix para: TypeError: Cannot read properties of null (reading 'focusableElement')
     * en FieldWrapper.getFocusableElement.
     *
     * Ocurre en listas one2many muy largas (ej: pedidos de venta con 700+ líneas,
     * usando "Ver todo") cuando el usuario hace click de celda en celda muy rápido
     * sin guardar: el widget de la fila anterior a veces ya está destruido cuando
     * el core intenta togglearle el foco.
     */
    patch(ListRenderer.prototype, 'sale_enhancement.safe_toggle_widgets', {

        // Filtra widgets nulos/destruidos antes de que el core intente
        // leer propiedades sobre ellos
        _toggleWidgets: function (widgets) {
            const safeWidgets = (widgets || []).filter(w => w != null);
            return this._super(safeWidgets);
        },

        // Red de seguridad adicional: si igual explota en otro punto del
        // ciclo de selección de celda, lo atajamos sin romper la UI
        _selectCell: function () {
            try {
                return this._super.apply(this, arguments);
            } catch (e) {
                console.warn('[sale_enhancement] Error ignorado en _selectCell:', e);
                return Promise.resolve();
            }
        },

        _onCellClick: function (ev) {
            try {
                return this._super.apply(this, arguments);
            } catch (e) {
                console.warn('[sale_enhancement] Error ignorado en _onCellClick:', e);
                return Promise.resolve(); // para no romper la UI si falla el click
            }
        },
    });
});