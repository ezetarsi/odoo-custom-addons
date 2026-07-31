odoo.define(
    'wms_enhancement.many2many_tags_open_wms',
    function (require) {
        "use strict";

        var relationalFields = require('web.relational_fields');
        var fieldRegistry = require('web.field_registry');

        var Many2ManyTagsOpen =
            relationalFields.FieldMany2ManyTags.extend({

                events: _.extend(
                    {},
                    relationalFields.FieldMany2ManyTags.prototype.events,
                    {
                        'click .badge': '_onOpenRelatedRecord',
                    }
                ),

                start: function () {
                    var result = this._super.apply(this, arguments);

                    this.$el.addClass('o_many2many_tags_open_wms');

                    return result;
                },

                /**
                 * Abre el registro relacionado correspondiente
                 * a la etiqueta seleccionada.
                 */
                _onOpenRelatedRecord: function (ev) {
                    // Solo abrir registros cuando el campo está readonly.
                    if (this.mode !== 'readonly') {
                        return;
                    }

                    // Evitar conflicto con el botón de eliminar etiqueta.
                    if ($(ev.target).closest('.o_delete').length) {
                        return;
                    }

                    ev.preventDefault();
                    ev.stopPropagation();

                    var resId = parseInt(
                        $(ev.currentTarget).data('id'),
                        10
                    );

                    if (!resId) {
                        return;
                    }

                    var self = this;

                    var context = this.record.getContext({
                        fieldName: this.name,
                        viewType: this.viewType,
                    });

                    return this._rpc({
                        model: this.field.relation,
                        method: 'get_formview_action',
                        args: [[resId]],
                        context: context,
                    }).then(function (action) {
                        self.trigger_up('do_action', {
                            action: action,
                        });
                    });
                },

            });

        fieldRegistry.add(
            'many2many_tags_open_wms',
            Many2ManyTagsOpen
        );
    }
);