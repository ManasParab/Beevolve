(() => {
  const panel = document.getElementById("qa-ai-credits");
  const dialog = document.getElementById("qa-credit-dialog");
  const options = document.getElementById("qa-credit-options");
  const note = document.getElementById("qa-credit-status");
  const buy = document.getElementById("qa-credit-buy");
  const pay = document.getElementById("qa-credit-pay");
  const history = document.getElementById("qa-credit-history");
  const historyDialog = document.getElementById("qa-credit-history-dialog");
  const historyStatus = document.getElementById("qa-credit-history-status");
  const feedback = document.getElementById("qa-credit-feedback");
  const dateFormat = new Intl.DateTimeFormat("en-IN", {dateStyle: "medium"});
  let feedbackTimer;

  function notify(message) {
    clearTimeout(feedbackTimer);
    feedback.textContent = message;
    feedbackTimer = setTimeout(() => { feedback.textContent = ""; }, 6000);
  }

  function text(tag, value, className = "") {
    const element = document.createElement(tag);
    element.textContent = value;
    element.className = className;
    return element;
  }

  const base = window.BEEVOLVE_API_BASE || (["localhost", "127.0.0.1"].includes(location.hostname)
    ? "http://" + location.hostname + ":8000" : location.origin);

  async function request(path, body, method = "GET", retried = false) {
    const response = await fetch(base + path, {
      method, credentials: "include", headers: {"Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)
    });
    if (response.status === 401 && !retried) {
      const refresh = await fetch(base + "/api/auth/refresh", {method: "POST", credentials: "include"});
      if (refresh.ok) return request(path, body, method, true);
    }
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Request failed.");
    return result;
  }

  const money = (amount, currency) => new Intl.NumberFormat("en-IN", {style: "currency", currency}).format(amount / 100);
  let packages = [];
  function action(label, handler) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "qa-credit-link";
    button.textContent = label;
    button.onclick = handler;
    return button;
  }

  async function load() {
    const data = await request("/api/payments/credits");
    if (!data.available) return;
    panel.hidden = false;
    packages = data.packages;
    buy.disabled = !data.eligible || packages.length === 0;
    document.getElementById("qa-credit-eligibility").textContent = data.eligible
      ? "" : "An active eligible AI service is required to buy credits.";
    const limit = data.daily_limit;
    const remaining = Math.max(0, limit - data.daily_used);
    document.getElementById("qa-credit-daily").textContent = limit === null ? "Unavailable" :
      limit === -1 ? "Unlimited" : remaining + " / " + limit;
    const meter = document.getElementById("qa-credit-meter");
    meter.hidden = !(limit > 0);
    meter.max = Math.max(1, limit);
    meter.value = remaining;
    document.getElementById("qa-credit-purchased").textContent = data.purchased;
    history.replaceChildren();
    if (!data.history.length) {
      history.append(text("p", "No credit purchases yet.", "settings-description"));
    }
    for (const row of data.history) {
      const entry = document.createElement("article");
      entry.className = "qa-credit-row";
      const heading = document.createElement("div");
      heading.className = "qa-credit-row-head";
      heading.append(text("strong", row.package_name), text("strong", money(row.amount, row.currency)));
      const meta = document.createElement("div");
      meta.className = "qa-credit-meta";
      const status = row.captured_payment_id ? "Paid" : row.order_status === "failed" ? "Payment failed" :
        row.payment_status === "submitted" ? "Authorized · awaiting capture" : "Awaiting capture";
      const date = dateFormat.format(new Date(row.captured_at || row.created_date));
      meta.append(date + " · " + row.credits + (row.captured_payment_id ? " credits purchased · " : " credits · "),
                  text("span", status, row.captured_payment_id ? "qa-credit-paid" : ""));
      entry.append(heading, meta);
      if (row.captured_payment_id) {
        entry.append(text("small", "Payment reference: " + row.captured_payment_id, "qa-credit-ref"));
      }
      if (row.pdf_available) {
        const link = text("a", "Download Invoice PDF", "qa-credit-link");
        link.href = base + "/api/subscriptions/invoices/" + encodeURIComponent(row.invoice_id);
        entry.append(link);
      } else if (!row.captured_payment_id) {
        entry.append(action("Check payment", async () => {
          try {
            const result = await request("/api/payments/credits/recover/" + encodeURIComponent(row.provider_order_id), undefined, "POST");
            historyStatus.textContent = result.success ? "" : result.message;
            if (result.success) notify(result.message);
            await load();
          } catch (error) {
            historyStatus.textContent = error.message;
          }
        }));
      }
      history.append(entry);
    }
  }

  document.getElementById("qa-credit-history-open").onclick = () => {
    historyStatus.textContent = "";
    historyDialog.showModal();
    load().catch(error => { historyStatus.textContent = error.message; });
  };
  document.getElementById("qa-credit-history-close").onclick = () => historyDialog.close();

  buy.onclick = () => {
    note.textContent = "";
    options.replaceChildren();
    packages.forEach((pack, index) => {
      const label = document.createElement("label");
      label.className = "qa-credit-choice";
      const input = document.createElement("input");
      input.type = "radio";
      input.name = "qa-credit-package";
      input.value = pack.id;
      input.checked = index === 0;
      const description = document.createElement("span");
      description.append(text("strong", pack.name));
      label.append(input, description, text("strong", money(pack.amount, pack.currency)));
      options.append(label);
    });
    dialog.showModal();
  };

  document.getElementById("qa-credit-close").onclick = () => dialog.close();
  function checkoutScript() {
    if (window.Razorpay) return Promise.resolve();
    return new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "https://checkout.razorpay.com/v1/checkout.js";
      script.onload = resolve;
      script.onerror = () => reject(new Error("Razorpay Checkout could not load."));
      document.head.append(script);
    });
  }
  pay.onclick = async () => {
    const pack = packages.find(item => item.id === options.querySelector("input:checked")?.value);
    if (!pack) return;
    pay.disabled = true;
    try {
      await checkoutScript();
      const order = await request("/api/payments/credits/orders", {package_id: pack.id, expected_amount: pack.amount}, "POST");
      dialog.close();
      const checkout = new window.Razorpay({
        key: order.key_id, order_id: order.id, amount: order.amount, currency: order.currency,
        name: "Beevolve", description: "QA AI Credit Top-Up",
        handler: async result => {
          try {
            const checked = await request("/api/payments/verify", {
              razorpay_order_id: result.razorpay_order_id,
              razorpay_payment_id: result.razorpay_payment_id,
              razorpay_signature: result.razorpay_signature
            }, "POST");
            notify(checked.message);
          } catch (error) {
            notify(error.message + " Use Check payment before trying again.");
          }
          await load().catch(() => {});
        },
        modal: {ondismiss: () => load().catch(() => {})}
      });
      checkout.open();
    } catch (error) {
      note.textContent = error.message;
    } finally {
      pay.disabled = false;
    }
  };

  load().catch(() => {});
})();
