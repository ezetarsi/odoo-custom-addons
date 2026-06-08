odoo.define('account_enhancement.vendor_due_banner', function (require) {
    "use strict";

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

            /*
                Lo ponemos DESPUÉS del navbar de Odoo,
                no arriba de todo el body.
            */
            const $navbar = $('.o_main_navbar');

            if ($navbar.length) {
                $navbar.after($banner);
            } else {
                $('body').prepend($banner);
            }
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
        setTimeout(function () {
            removeBanner();
        }, 36000);
    }

    function loadCurrentBanner() {
        ajax.jsonRpc('/vendor_due_banner/current', 'call', {}).then(function (result) {
            console.log('Respuesta /vendor_due_banner/current:', result);
            renderBanner(result);
        }).guardedCatch(function (error) {
            console.error('Error llamando /vendor_due_banner/current:', error);
        });
    }

    $(document).ready(function () {
        console.log('BANNER JS CARGADO DESDE account_enhancement');
        loadCurrentBanner();
    });
});