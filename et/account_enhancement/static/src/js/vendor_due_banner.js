odoo.define('account_enhancement.vendor_due_banner', function (require) {
    "use strict";

    console.log('BANNER JS CARGADO DESDE account_enhancement');

    const ajax = require('web.ajax');

    function removeBanner() {
        $('.o_vendor_due_top_banner').remove();
        $('body').removeClass('o_vendor_due_top_banner_visible');
    }

    function renderBanner(payload) {
        console.log('Vendor Due Banner payload recibido:', payload);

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

    $(document).ready(function () {
        console.log('BANNER document ready ejecutado');

        ajax.jsonRpc('/vendor_due_banner/current', 'call', {}).then(function (result) {
            console.log('Respuesta /vendor_due_banner/current:', result);
            renderBanner(result);
        }).guardedCatch(function (error) {
            console.error('Error llamando /vendor_due_banner/current:', error);
        });
    });
});