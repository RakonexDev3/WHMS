// Copyright (c) 2026, Rakonex and contributors
// For license information, please see license.txt

const purchase_order_settings =
    frappe.listview_settings["Purchase Order"] || {};

const original_onload = purchase_order_settings.onload;

frappe.listview_settings["Purchase Order"] = {
    ...purchase_order_settings,

    onload(listview) {
        if (original_onload) {
            original_onload.call(this, listview);
        }

        listview.page.add_inner_button(
            __("Fetch Purchase Orders"),
            () => {
                frappe.confirm(
                    __("Fetch the latest Purchase Orders from External ERP?"),
                    () => {
                        frappe.call({
                            method: "warehouse_management.events.external_purchase_order.import_external_purchase_orders",
                            type: "POST",
                            freeze: true,
                            freeze_message: __("Fetching Purchase Orders..."),

                            callback(r) {
                                const data = r.message;

                                if (!data) {
                                    frappe.msgprint({
                                        title: __("External Purchase Order Import"),
                                        message: __("No response received from server."),
                                        indicator: "red"
                                    });
                                    return;
                                }

                                const created = data.created || [];
                                const skipped = data.skipped || [];
                                const failed = data.failed || [];

                                let message = `
                                    <p><b>Created:</b> ${created.length}</p>
                                    <p><b>Skipped:</b> ${skipped.length}</p>
                                    <p><b>Failed:</b> ${failed.length}</p>
                                `;

                                if (created.length) {
                                    message += `
                                        <hr>
                                        <b>Created Purchase Orders:</b>
                                        <div style="max-height: 300px; overflow-y: auto; margin-top: 10px;">
                                    `;

                                    created.forEach(row => {
                                        const po = encodeURIComponent(row.erpnext_po);

                                        message += `
                                            <p>
                                                ${frappe.utils.escape_html(row.external_po)}
                                                →
                                                <a href="/app/purchase-order/${po}">
                                                    ${frappe.utils.escape_html(row.erpnext_po)}
                                                </a>
                                            </p>
                                        `;
                                    });

                                    message += `</div>`;
                                }

                                if (failed.length) {
                                    message += `
                                        <hr>
                                        <b>Failed Purchase Orders:</b>
                                        <div style="max-height: 200px; overflow-y: auto; margin-top: 10px;">
                                    `;

                                    failed.forEach(row => {
                                        message += `
                                            <p>
                                                ${frappe.utils.escape_html(row.external_po)}:
                                                ${frappe.utils.escape_html(row.reason)}
                                            </p>
                                        `;
                                    });

                                    message += `</div>`;
                                }

                                if (!created.length && !failed.length) {
                                    message += `
                                        <hr>
                                        <p>All fetched Purchase Orders have already been imported.</p>
                                    `;
                                }

                                const dialog = new frappe.ui.Dialog({
                                    title: __("External Purchase Order Import"),
                                    fields: [
                                        {
                                            fieldtype: "HTML",
                                            fieldname: "import_result"
                                        }
                                    ],
                                    primary_action_label: __("Close"),
                                    primary_action() {
                                        dialog.hide();
                                    }
                                });

                                dialog.show();

                                dialog.fields_dict.import_result.$wrapper.html(message);

                                listview.refresh();
                            }
                        });
                    }
                );
            }
        );
    }
};