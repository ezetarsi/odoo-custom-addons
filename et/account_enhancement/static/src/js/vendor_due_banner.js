odoo.define('account_enhancement.vendor_due_banner', function (require) {
    "use strict";

    const ajax = require('web.ajax');
    const session = require('web.session');
    const bus = require('bus.bus').bus;

    function getDbName() {
        if (session.db) {
            return session.db;
        }

        if (session.session_info && session.session_info.db) {
            return session.session_info.db;
        }

        if (odoo.session_info && odoo.session_info.db) {
            return odoo.session_info.db;
        }

        return false;
    }

    function getChannel() {
        const dbName = getDbName();

        console.log('Vendor Due Banner DB detectada:', dbName);

        return 'vendor_due_banner_' + dbName + '_' + session.uid;
    }

    function removeBanner() {
        $('.o_vendor_due_top_banner').remove();
        $('body').removeClass('o_vendor_due_top_banner_visible');
    }

    function renderBanner(payload) {
        console.log('Vendor Due Banner payload:', payload);

        if (!payload || !payload.show || !payload.message) {
            removeBanner();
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
    }

    function loadCurrentBanner() {
        ajax.jsonRpc('/vendor_due_banner/current', 'call', {}).then(function (result) {
            console.log('Vendor Due Banner current:', result);
            renderBanner(result);
        }).guardedCatch(function (error) {
            console.error('Error cargando /vendor_due_banner/current:', error);
        });
    }

    function startBus() {
        const channel = getChannel();

        console.log('Vendor Due Banner channel:', channel);

        bus.add_channel(channel);

        bus.on('notification', null, function (notifications) {
            console.log('Vendor Due Banner notifications:', notifications);

            notifications.forEach(function (notification) {
                let notifChannel = false;
                let notifType = false;
                let payload = false;

                if (Array.isArray(notification)) {
                    notifChannel = notification[0];

                    if (notification.length === 2) {
                        const message = notification[1] || {};
                        notifType = message.type;
                        payload = message.payload || message;
                    }

                    if (notification.length === 3) {
                        notifType = notification[1];
                        payload = notification[2];
                    }
                }

                if (notifChannel !== channel) {
                    return;
                }

                if (notifType !== 'vendor_due_banner') {
                    return;
                }

                renderBanner(payload);
            });
        });

        bus.start_polling();
    }

    $(document).ready(function () {
        console.log('Vendor Due Banner JS cargado correctamente desde account_enhancement');
        loadCurrentBanner();
        startBus();
    });
});