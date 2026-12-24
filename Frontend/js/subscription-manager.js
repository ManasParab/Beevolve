(function (global) {
  "use strict";

  const OFFICIAL_SERVICES = new Set([
    "resume-architect",
    "career-toolkit",
    "portfolio-review",
    "career-roadmap",
  ]);

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#039;",
    }[ch]));
  }

  function formatDate(value) {
    if (!value) return "Not available";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "Not available";
    return date.toLocaleDateString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  }

  function humanizeStatus(value) {
    return String(value || "unknown").replace(/[_-]+/g, " ");
  }

  function subscriptionMoney(amount, currency) {
    return new Intl.NumberFormat("en-IN", {
      style: "currency",
      currency: currency || "INR",
      maximumFractionDigits: 2,
    }).format(Number(amount || 0) / 100);
  }

  function isOfficialService(slug) {
    return OFFICIAL_SERVICES.has(slug);
  }

  function getSubscriptionName(item) {
    const plan = item?.mst_plan || item?.plan || {};
    const product =
      plan?.mst_product ||
      plan?.product ||
      item?.mst_product ||
      item?.product ||
      {};
    return (
      product?.name ||
      item?.product_name ||
      plan?.name ||
      item?.plan_name ||
      "Beevolve service"
    );
  }

  function hasAccess(item) {
    return (
      item?.subscription_status === "active" &&
      (!item.starts_at || Date.parse(item.starts_at) <= Date.now()) &&
      (!item.expires_at || Date.parse(item.expires_at) > Date.now())
    );
  }

  function getAgreements(items) {
    return (items || []).filter(
      (item) =>
        item.provider_subscription_id &&
        (item.auto_renew ||
          ["pending", "authenticated", "halted", "paused"].includes(
            item.auth_status
          ))
    );
  }

  function summarizeSubscriptions(rows) {
    const filtered = (rows || []).filter(
      (item) =>
        item &&
        typeof item === "object" &&
        isOfficialService(item.mst_plan?.mst_product?.slug || item.product_slug)
    );
    const byProduct = new Map();
    for (const item of filtered) {
      if (!byProduct.has(item.product_id)) byProduct.set(item.product_id, []);
      byProduct.get(item.product_id).push(item);
    }

    const current = [...byProduct.values()]
      .map((items) => {
        const paid = items.filter(hasAccess);
        const itemAgreements = getAgreements(items);
        if (!paid.length) {
          const expired = items
            .filter(
              (row) => row.expires_at && Date.parse(row.expires_at) <= Date.now()
            )
            .sort((a, b) => Date.parse(b.expires_at) - Date.parse(a.expires_at))[0];
          const fallback = expired || (itemAgreements.length ? items[0] : null);
          return fallback
            ? {
                item: fallback,
                expiry: fallback.expires_at || null,
                agreements: itemAgreements,
                expired: true,
              }
            : null;
        }
        const item = paid[0];
        let expiry = item.expires_at;
        for (const period of items
          .filter((p) => p.subscription_status === "active")
          .sort((l, r) => Date.parse(l.starts_at) - Date.parse(r.starts_at))) {
          if (!expiry) break;
          if (
            Date.parse(period.starts_at) <= Date.parse(expiry) &&
            (!period.expires_at || Date.parse(period.expires_at) > Date.parse(expiry))
          ) {
            expiry = period.expires_at;
          }
        }
        return { item, expiry, agreements: itemAgreements };
      })
      .filter(Boolean);

    return {
      activeCount: current.filter((entry) => !entry.expired).length,
      current,
    };
  }

  function clearManageQueryParams() {
    if (!global.location?.search) return;
    const url = new URL(global.location.href);
    let changed = false;
    for (const key of ["manage", "action"]) {
      if (url.searchParams.has(key)) {
        url.searchParams.delete(key);
        changed = true;
      }
    }
    if (changed && global.history?.replaceState) {
      const next = url.pathname + (url.searchParams.toString() ? `?${url.searchParams}` : "") + url.hash;
      global.history.replaceState(global.history.state, "", next);
    }
  }

  function createApiClient(apiBase) {
    let refreshPromise = null;

    async function tryRefreshSession() {
      if (!refreshPromise) {
        refreshPromise = fetch(`${apiBase}/api/auth/refresh`, {
          method: "POST",
          credentials: "include",
        })
          .then((r) => r.ok)
          .catch(() => false)
          .finally(() => {
            refreshPromise = null;
          });
      }
      return refreshPromise;
    }

    async function api(path, options = {}, _retried = false) {
      const response = await fetch(`${apiBase}${path}`, {
        credentials: "include",
        ...options,
        headers: {
          ...(options.body ? { "Content-Type": "application/json" } : {}),
          ...(options.headers || {}),
        },
      });
      if (
        response.status === 401 &&
        !_retried &&
        !path.startsWith("/api/auth/refresh") &&
        !path.startsWith("/api/auth/logout")
      ) {
        const refreshed = await tryRefreshSession();
        if (refreshed) {
          return api(path, options, true);
        }
      }
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        const err = new Error(
          typeof body.detail === "string"
            ? body.detail
            : body.message || "Request failed."
        );
        err.status = response.status;
        throw err;
      }
      return body;
    }

    return { api, tryRefreshSession };
  }

  function createSubscriptionUI({ api, apiBase, onUpdated }) {
    function openSubscriptionDialog(title, description, actions = [], options = {}) {
      let dialog = document.getElementById("subscription-dialog");
      if (!dialog) {
        dialog = document.createElement("dialog");
        dialog.id = "subscription-dialog";
        dialog.className = "profile-dialog subscription-dialog";
        dialog.setAttribute("aria-labelledby", "subscription-dialog-title");
        dialog.addEventListener("cancel", (event) => {
          if (dialog.dataset.busy === "true") event.preventDefault();
        });
        document.body.append(dialog);
      }
      dialog.replaceChildren();
      dialog.classList.toggle("renewal-dialog", Boolean(options.total));

      const dismiss = () => {
        if (dialog.dataset.busy !== "true") dialog.close();
      };

      const header = document.createElement("header");
      header.className = "subscription-dialog-heading";
      header.innerHTML = `<span class="settings-eyebrow">${escapeHtml(options.label || "Subscription")}</span>
        <h2 id="subscription-dialog-title">${escapeHtml(title)}</h2>
        ${options.active ? '<span class="subscription-badge active">Active</span>' : ""}`;

      const closeIcon = document.createElement("button");
      closeIcon.className = "dialog-close";
      closeIcon.type = "button";
      closeIcon.setAttribute("aria-label", "Close dialog");
      closeIcon.textContent = "×";
      closeIcon.onclick = dismiss;
      header.append(closeIcon);
      dialog.append(header);

      if (description) {
        const details = document.createElement("p");
        details.className = "settings-description";
        details.textContent = description;
        dialog.append(details);
      }

      if (options.facts?.length) {
        const facts = document.createElement("dl");
        facts.className = "subscription-facts settings-facts";
        for (const [label, value] of options.facts) {
          facts.insertAdjacentHTML(
            "beforeend",
            `<div><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)}</dd></div>`
          );
        }
        dialog.append(facts);
      }

      if (options.note) {
        const note = document.createElement("p");
        note.className = "settings-note";
        note.innerHTML = `<span aria-hidden="true">ⓘ</span><span>${escapeHtml(options.note)}</span>`;
        dialog.append(note);
      }

      if (options.total) {
        dialog.insertAdjacentHTML(
          "beforeend",
          `<div class="renewal-total"><span>Total Payable</span><strong>${escapeHtml(options.total)}</strong></div><p class="settings-description">One-time payment. No automatic future charges.</p>`
        );
      }

      const message = document.createElement("p");
      message.className = "profile-message error settings-error";
      message.setAttribute("role", "status");

      const buttons = document.createElement("footer");
      buttons.className = "dialog-actions settings-actions";

      const closeBtn = document.createElement("button");
      closeBtn.type = "button";
      closeBtn.textContent = options.close || (actions.length ? "Close" : "Done");
      closeBtn.onclick = dismiss;
      buttons.append(closeBtn);

      const makeAction = (label, action, className) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = className;
        button.textContent = label;
        button.onclick = async () => {
          if (dialog.dataset.busy === "true") return;
          const controls = [...dialog.querySelectorAll("button")];
          controls.forEach((control) => {
            control.disabled = true;
          });
          dialog.dataset.busy = "true";
          message.textContent = "";
          try {
            await action();
          } catch (error) {
            message.textContent = error.message || "Request failed.";
          } finally {
            delete dialog.dataset.busy;
            controls.forEach((control) => {
              control.disabled = false;
            });
          }
        };
        return button;
      };

      for (const [label, desc, action] of options.links || []) {
        const row = makeAction(label, action, "settings-link");
        row.innerHTML = `<span class="settings-link-icon" aria-hidden="true">${label === "Invoices" ? "▤" : "◷"}</span><span><strong>${escapeHtml(label)}</strong><small>${escapeHtml(desc)}</small></span><span aria-hidden="true">›</span>`;
        dialog.append(row);
      }

      if (options.agreements?.length) {
        const section = document.createElement("section");
        section.className = "settings-agreements";
        section.innerHTML = "<h3>Billing agreements</h3>";
        for (const [label, desc, action] of options.agreements) {
          const row = document.createElement("div");
          row.innerHTML = `<strong>${escapeHtml(label)}</strong><small>${escapeHtml(desc)}</small>`;
          if (action) row.append(makeAction("Turn Off Auto-Renewal", action, "settings-stop"));
          section.append(row);
        }
        dialog.append(section);
      }

      actions.forEach(([label, action, kind], index) => {
        buttons.append(
          makeAction(label, action, kind || (index === 0 ? "save-profile" : ""))
        );
      });

      if (options.href) {
        const link = document.createElement("a");
        link.className = "save-profile settings-download";
        link.href = options.href;
        link.textContent = "Download Invoice";
        buttons.append(link);
      }

      dialog.append(message, buttons);
      if (options.total) {
        dialog.insertAdjacentHTML(
          "beforeend",
          '<p class="settings-security">Secure payment powered by Razorpay</p>'
        );
      }
      if (!dialog.open) dialog.showModal();
      closeIcon.focus({ preventScroll: true });
    }

    async function renewSubscription(
      item,
      expiry,
      billing = "manual",
      selectedPlanId = null,
      cachedPlans = null
    ) {
      const plans = cachedPlans || (await api("/api/subscriptions/plans")).plans;
      const servicePlans = plans.filter((plan) => plan.product_id === item.product_id);
      const variants = servicePlans.filter((p) => p.checkout_scope === "test");
      const manual =
        variants.find((p) => p.plan_id === selectedPlanId) ||
        variants.find((p) => p.plan_interval === "monthly") ||
        servicePlans.find((p) => !p.recurring_only && p.plan_interval !== "monthly") ||
        servicePlans.find((p) => !p.recurring_only);
      const monthly =
        servicePlans.find((p) => p.autopay_enabled && p.recurring_only) ||
        servicePlans.find((p) => p.autopay_enabled);
      if (!manual || (billing === "auto" && !monthly)) {
        throw new Error("This checkout option is currently unavailable.");
      }

      const expected = new Date(Math.max(Date.now(), Date.parse(expiry) || 0));
      expected.setUTCDate(expected.getUTCDate() + manual.duration_days);
      const query = new URLSearchParams({
        service: getSubscriptionName(item),
        plan_id: manual.plan_id,
        billing,
      });
      if (monthly) query.set("autopay_plan_id", monthly.plan_id);
      const automatic = billing === "auto";

      openSubscriptionDialog(
        `Renew ${getSubscriptionName(item)}`,
        automatic
          ? "Razorpay will ask you to authorize scheduled monthly charges."
          : "Any remaining paid days are preserved when you extend your access.",
        [
          [
            "Continue to Payment",
            () => {
              window.location.assign(`checkout.html?${query}`);
            },
          ],
        ],
        automatic
          ? {
              label: "Auto-Renewal",
              close: "Cancel",
              facts: [
                [
                  "Monthly amount",
                  subscriptionMoney(monthly.amount_paise, monthly.currency),
                ],
                ["Billing cycles", monthly.billing_cycles],
              ],
            }
          : {
              label: "Extend Your Access",
              close: "Cancel",
              facts: [
                ["Current expiry", expiry ? formatDate(expiry) : "Unavailable"],
                ["Renewal duration", `${manual.duration_days} days`],
                ["Billing method", "Manual Renewal"],
              ],
              note: `Expected new expiry · ${formatDate(expected)}`,
              total: subscriptionMoney(manual.amount_paise, manual.currency),
            }
      );

      if (!automatic && variants.length > 1) {
        const dialog = document.getElementById("subscription-dialog");
        const label = document.createElement("label");
        label.className = "settings-description";
        label.textContent = "Renewal option ";
        const select = document.createElement("select");
        for (const plan of [...variants].sort(
          (a, b) => a.duration_days - b.duration_days
        )) {
          select.add(
            new Option(
              `${plan.duration_days} days · ${subscriptionMoney(plan.amount_paise, plan.currency)}`,
              plan.plan_id,
              false,
              plan.plan_id === manual.plan_id
            )
          );
        }
        select.onchange = () =>
          renewSubscription(item, expiry, billing, select.value, plans);
        label.append(select);
        dialog.insertBefore(label, dialog.querySelector(".settings-facts"));
      }
    }

    function openManageDialog(entry, mode) {
      const { item, expiry, agreements } = entry;
      const name = getSubscriptionName(item);
      const actions = [];
      if (!agreements.length) {
        actions.push(["Renew Manually", () => renewSubscription(item, expiry)]);
        if (!hasAccess(item)) {
          actions.push([
            "Enable Auto-Renewal",
            () => renewSubscription(item, expiry, "auto"),
          ]);
        }
      }

      const openHistory = async () => {
        const { history } = await api("/api/subscriptions/history");
        const entries = history.filter((row) => row.product_id === item.product_id);
        openSubscriptionDialog(
          name,
          entries.length ? "" : "No transactions are available.",
          [],
          { label: "Payment History" }
        );
        const dialog = document.getElementById("subscription-dialog");
        for (const row of entries) {
          const histRow = document.createElement("article");
          histRow.className = "subscription-history-row";
          const statusText = row.verified_paid
            ? `Paid · ${subscriptionMoney(row.amount, row.currency)}`
            : { failed: "Payment Failed", cancelled: "Cancelled" }[row.order_status] ||
              "Payment Pending";
          histRow.textContent = `${formatDate(row.payment_date || row.created_date)} · ${statusText}`;
          if (row.order_status === "pending" && row.checkout_subscription_id) {
            const button = document.createElement("button");
            button.className = "profile-edit";
            button.textContent = "Discard Checkout";
            button.onclick = () =>
              openSubscriptionDialog(
                "Discard Checkout",
                "Beevolve will verify that this setup has no payment or billing obligation before closing it.",
                [
                  [
                    "Confirm Discard",
                    async () => {
                      await api(
                        `/api/subscriptions/orders/${encodeURIComponent(row.order_id)}/discard-recurring-checkout`,
                        { method: "POST" }
                      );
                      if (onUpdated) await onUpdated();
                      openSubscriptionDialog(
                        "Checkout discarded",
                        "You can return to Explore Services to start a replacement."
                      );
                    },
                  ],
                ],
                { close: "Keep Checkout" }
              );
            histRow.append(button);
          }
          dialog.insertBefore(histRow, dialog.querySelector(".settings-actions"));
        }
      };

      const openInvoices = async () => {
        const { invoices } = await api(
          `/api/subscriptions/products/${encodeURIComponent(item.product_id)}/invoices`
        );
        openSubscriptionDialog(
          name,
          invoices.length ? "" : "No invoices are available for this service.",
          [],
          { label: "Invoices" }
        );
        const dialog = document.getElementById("subscription-dialog");
        for (const invoice of invoices) {
          const invRow = document.createElement("article");
          invRow.className = "subscription-history-row";
          const stateText = invoice.pdf_available
            ? "Paid"
            : invoice.state === "queued"
              ? "Invoice Processing"
              : "Invoice Temporarily Unavailable";
          invRow.innerHTML = `<div><strong>${escapeHtml(invoice.invoice_number || "Invoice")}</strong>
            <p>${escapeHtml(formatDate(invoice.paid_date))} · ${escapeHtml(subscriptionMoney(invoice.amount, invoice.currency))}</p>
            <p>${invoice.recurring ? "Monthly Subscription" : "One-Time Payment"} · ${stateText}</p></div>`;
          if (invoice.pdf_available) {
            const rowActions = document.createElement("div");
            rowActions.className = "subscription-actions";
            const downloadUrl = `${apiBase}/api/subscriptions/invoices/${encodeURIComponent(invoice.id)}`;
            const viewBtn = document.createElement("button");
            viewBtn.type = "button";
            viewBtn.className = "profile-edit";
            viewBtn.textContent = "View Invoice";
            viewBtn.onclick = () => {
              openSubscriptionDialog(
                invoice.invoice_number || "Invoice",
                "",
                [["Back to Invoices", openInvoices]],
                {
                  label: "Paid invoice",
                  href: downloadUrl,
                  facts: [
                    ["Payment Status", "Paid"],
                    ["Service", invoice.service_name],
                    ["Customer", invoice.customer_name],
                    ["Invoice Date", formatDate(invoice.paid_date)],
                    [
                      "Billing Method",
                      invoice.recurring ? "Monthly Subscription" : "One-Time Payment",
                    ],
                    [
                      "Total Paid",
                      subscriptionMoney(invoice.amount, invoice.currency),
                    ],
                    [
                      "Outstanding Balance",
                      subscriptionMoney(0, invoice.currency),
                    ],
                    ...(invoice.access_valid_until
                      ? [["Access Valid Until", formatDate(invoice.access_valid_until)]]
                      : []),
                  ],
                }
              );
              const ref = document.createElement("details");
              const summary = document.createElement("summary");
              summary.textContent = "Payment reference";
              const value = document.createElement("p");
              value.textContent = invoice.payment_reference;
              ref.append(summary, value);
              const details = document.getElementById("subscription-dialog");
              details.insertBefore(ref, details.querySelector(".settings-actions"));
            };
            const downloadLink = document.createElement("a");
            downloadLink.className = "profile-edit";
            downloadLink.href = downloadUrl;
            downloadLink.textContent = "Download Invoice PDF";
            rowActions.append(viewBtn, downloadLink);
            invRow.append(rowActions);
          }
          dialog.insertBefore(invRow, dialog.querySelector(".settings-actions"));
        }
      };

      if (mode === "history") {
        openHistory().catch((error) =>
          openSubscriptionDialog("Payment History", error.message)
        );
        return;
      }

      const next = agreements
        .filter((a) => a.next_charge_at && a.provider_confirmed_next_payment)
        .sort((a, b) => Date.parse(a.next_charge_at) - Date.parse(b.next_charge_at))[0];
      const recurring = agreements[0];
      const billing = agreements.map((agreement, index) => [
        `Agreement ${index + 1} · ${agreement.provider_subscription_id}`,
        `${subscriptionMoney(agreement.mst_plan.amount, agreement.mst_plan.currency)} monthly · ${
          agreement.provider_confirmed_next_payment && agreement.next_charge_at
            ? formatDate(agreement.next_charge_at)
            : "Not Scheduled"
        }`,
        agreement.auto_renew
          ? () => {
              openSubscriptionDialog(
                "Turn Off Auto-Renewal",
                "Future charges for this agreement will stop. Your remaining access will stay available.",
                [
                  [
                    "Turn Off Auto-Renewal",
                    async () => {
                      await api(
                        `/api/subscriptions/${encodeURIComponent(agreement.id)}/turn-off-auto-renewal`,
                        { method: "POST" }
                      );
                      if (onUpdated) await onUpdated();
                      openSubscriptionDialog(
                        "Billing agreement closed",
                        "Any other billing agreements remain in effect.",
                        [],
                        {
                          facts: [
                            ["Service", name],
                            [
                              "Access Valid Until",
                              expiry ? formatDate(expiry) : "End of paid period",
                            ],
                          ],
                        }
                      );
                    },
                  ],
                ],
                {
                  label: "Billing settings",
                  close: "Keep Auto-Renewal",
                  facts: [
                    ["Service", name],
                    [
                      "Access Valid Until",
                      expiry ? formatDate(expiry) : "End of paid period",
                    ],
                  ],
                }
              );
            }
          : null,
      ]);

      const eligible = agreements.filter((agreement) => agreement.auto_renew);
      if (eligible.length > 1) {
        actions.push([
          "Turn Off All Auto-Renewals",
          () => {
            openSubscriptionDialog(
              "Turn Off All Auto-Renewals",
              `${eligible.length} billing agreements for ${name} will be checked. Closing them stops future automatic charges and preserves remaining access.`,
              [
                [
                  "Confirm Turn Off All",
                  async () => {
                    const failures = [];
                    for (const agreement of eligible) {
                      try {
                        await api(
                          `/api/subscriptions/${encodeURIComponent(agreement.id)}/turn-off-auto-renewal`,
                          { method: "POST" }
                        );
                      } catch (error) {
                        failures.push(error.message);
                      }
                    }
                    if (onUpdated) await onUpdated();
                    openSubscriptionDialog(
                      failures.length
                        ? "Some agreements remain unresolved"
                        : "Selected agreements closed",
                      failures.length
                        ? `${eligible.length - failures.length} confirmed closed. ${failures.length} could not be confirmed. Review billing agreements before retrying.`
                        : "The selected agreements were confirmed closed. Review any other agreements in Subscription Settings."
                    );
                  },
                ],
              ],
              {
                close: "Keep Auto-Renewal",
                facts: [
                  ["Service", name],
                  ["Access Valid Until", expiry ? formatDate(expiry) : "Unavailable"],
                ],
              }
            );
          },
        ]);
      }

      const active = hasAccess(item);
      const amountLabel = recurring
        ? `${subscriptionMoney(recurring.mst_plan.amount, recurring.mst_plan.currency)} / month`
        : item.mst_plan?.amount != null
          ? `${subscriptionMoney(item.mst_plan.amount, item.mst_plan.currency)} one time`
          : "Unavailable";

      openSubscriptionDialog(name, "", actions, {
        label: "Subscription Settings",
        active,
        facts: [
          ["Access Valid Until", expiry ? formatDate(expiry) : "Unavailable"],
          [
            "Auto-Renewal",
            agreements.some((a) => a.auto_renew)
              ? "On"
              : agreements.length
                ? "Review agreements"
                : "Off",
          ],
          ["Billing Method", recurring ? "Monthly Auto-Renewal" : "Manual Renewal"],
          ["Billing Amount", amountLabel],
          ["Next Payment", next ? formatDate(next.next_charge_at) : "Not Scheduled"],
          ["Access Status", active ? "Available" : "Expired"],
          ...(Number.isInteger(recurring?.remaining_cycles)
            ? [["Remaining billing cycles", recurring.remaining_cycles]]
            : []),
        ],
        note:
          agreements.length > 1
            ? "Multiple agreements may result in multiple charges. Review each agreement below."
            : agreements.length
              ? "Manual renewal becomes available once all automatic billing agreements are closed."
              : active
                ? "You can enable Auto-Renewal after your current access expires."
                : "",
        links: [
          ["Payment History", "Review transactions for this service", openHistory],
          ["Invoices", "Find available paid invoice PDFs", openInvoices],
        ],
        agreements: billing,
      });
    }

    return {
      openSubscriptionDialog,
      renewSubscription,
      openManageDialog,
    };
  }

  global.BeevolveSubscriptionManager = {
    escapeHtml,
    formatDate,
    humanizeStatus,
    subscriptionMoney,
    isOfficialService,
    getSubscriptionName,
    hasAccess,
    getAgreements,
    summarizeSubscriptions,
    clearManageQueryParams,
    createApiClient,
    createSubscriptionUI,
  };
})(window);
