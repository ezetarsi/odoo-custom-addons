odoo.define('sale_enhancement.list_renderer_patch', function (require) {
    "use strict";

    console.log('[sale_enhancement] Cargando patch de FieldWrapper/ListRenderer...');

    const ListRenderer = require('web.ListRenderer');
    const FieldWrapper = require('web.FieldWrapper');
    const { patch } = require('web.utils');

    /**
     * FIX RAÍZ: en listas one2many muy largas (pedidos de venta con 700+
     * líneas, "Ver todo"), el widget FieldWrapper de una celda puede quedar
     * destruido (this.component = null) mientras todavía hay callbacks
     * pendientes que intentan actualizarlo (modifiers, foco, etc).
     * Guardamos ambos puntos de entrada conocidos.
     */
    patch(FieldWrapper.prototype, 'sale_enhancement.safe_field_wrapper', {
        updateModifiersValue: function () {
            if (!this.component) {
                console.warn('[sale_enhancement] ⚠️ updateModifiersValue evitado (componente null)');
                return;
            }
            return this._super.apply(this, arguments);
        },
        getFocusableElement: function () {
            if (!this.component) {
                console.warn('[sale_enhancement] ⚠️ getFocusableElement evitado (componente null)');
                return $();
            }
            return this._super.apply(this, arguments);
        },
    });

    // Red de contención adicional a nivel del renderer (por si aparece
    // un tercer call site del mismo problema)
    patch(ListRenderer.prototype, 'sale_enhancement.safe_toggle_widgets', {
        _toggleWidgets: function (widgets) {
            const safeWidgets = (widgets || []).filter(w => w != null);
            return this._super(safeWidgets);
        },
        _selectCell: function () {
            try {
                return this._super.apply(this, arguments);
            } catch (e) {
                console.warn('[sale_enhancement] ⚠️ Error ignorado en _selectCell:', e);
                return Promise.resolve();
            }
        },
        _onCellClick: function (ev) {
            try {
                return this._super.apply(this, arguments);
            } catch (e) {
                console.warn('[sale_enhancement] ⚠️ Error ignorado en _onCellClick:', e);
                return Promise.resolve();
            }
        },
    });
    console.log('[sale_enhancement] ✅ Patch de FieldWrapper/ListRenderer cargado correctamente');
});