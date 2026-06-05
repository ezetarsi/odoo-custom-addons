odoo.define('vendor_due_banner.vendor_due_banner', function (require) {
    "use strict";

    const AbstractService = require('web.AbstractService');
    const core = require('web.core');
    const session = require('web.session');
    const ajax = require('web.ajax');

    const VendorDueBannerService = AbstractService.extend({
        dependencies: ['bus_service'],

        start: function () {
            this._super.apply(this, arguments);

            const dbName = session.db || session.session_info.db;
            this.channel = 'vendor_due_banner_' + dbName + '_' + session.uid;

            this.call('bus_service', 'addChannel', this.channel);
            this.call('bus_service', 'onNotification', this, this._onNotification);
            this.call('bus_service', 'startPolling');

            this._loadCurrentBanner();
        },

        _loadCurrentBanner: function () {
            const self = this;

            ajax.jsonRpc('/vendor_due_banner/current', 'call', {}).then(function (result) {
                self._renderBanner(result);
            });
        },

        _onNotification: function (notifications) {
            const self = this;

            notifications.forEach(function (notification) {
                let channel;
                let type;
                let payload;

                if (Array.isArray(notification)) {
                    channel = notification[0];

                    const message = notification[1] || {};
                    type = message.type;
                    payload = message.payload || message;
                } else {
                    channel = notification.channel;
                    type = notification.type;
                    payload = notification.payload || {};
                }

                if (channel !== self.channel) {
                    return;
                }

                if (type !== 'vendor_due_banner') {
                    return;
                }

                self._renderBanner(payload);
            });
        },

        _renderBanner: function (payload) {
            if (!payload || !payload.show || !payload.message) {
                this._removeBanner();
                return;
            }

            let $banner = $('.o_vendor_due_top_banner');

            if (!$banner.length) {
                $banner = $('<div/>', {
                    class: 'o_vendor_due_top_banner',
                });

                $('body').prepend($banner);
            }

            $banner.html(
                $('<div/>', {
                    class: 'o_vendor_due_marquee',
                }).append(
                    $('<span/>', {
                        class: 'o_vendor_due_marquee_text',
                        text: payload.message,
                    })
                )
            );

            $('body').addClass('o_vendor_due_top_banner_visible');
        },

        _removeBanner: function () {
            $('.o_vendor_due_top_banner').remove();
            $('body').removeClass('o_vendor_due_top_banner_visible');
        },
    });

    core.serviceRegistry.add('vendor_due_banner_service', VendorDueBannerService);

    return VendorDueBannerService;
});