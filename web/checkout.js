/**
 * Shared simulated in-app Purchase / Checkout modal (Issued Error aesthetic).
 * Calls POST /api/orders, decrements S/M/L stock, logs analytics, and renders a receipt.
 */
window.FitzCheckout = (() => {
  let dialog = null;
  let activeItem = null;
  let activeSize = 'M';
  let onComplete = null;

  function effectiveSizes(item) {
    if (item && item.sizes && typeof item.sizes === 'object') return item.sizes;
    return { S: 1, M: 1, L: 1 };
  }

  function money(n) {
    return '$' + Number(n || 0).toFixed(2);
  }

  function ensureDialog() {
    if (dialog) return dialog;
    dialog = document.createElement('dialog');
    dialog.id = 'fitz-checkout-dialog';
    dialog.className = 'ie-dialog checkout-dialog';
    dialog.innerHTML = `
      <div class="ie-dialog-head">
        <div>
          <span class="eyebrow">SIMULATED CHECKOUT // DEMO ORDER</span>
          <h2 id="co-heading">Complete Purchase</h2>
        </div>
        <button id="co-close" class="icon-close" type="button" aria-label="Close checkout">×</button>
      </div>
      <div id="co-form-view">
        <div class="co-summary">
          <img id="co-img" alt="">
          <div class="co-summary-meta">
            <span id="co-brand" class="eyebrow"></span>
            <strong id="co-title"></strong>
            <div class="co-price-line">
              <span id="co-unit-price"></span>
              <span id="co-stock-badge" class="muted"></span>
            </div>
          </div>
        </div>
        <form id="co-form" class="co-form">
          <div class="co-row-2">
            <div class="field-group">
              <span class="field-label">Size</span>
              <div id="co-sizes" class="size-options compact" role="group" aria-label="Select size"></div>
            </div>
            <label>Quantity
              <input id="co-qty" name="quantity" type="number" min="1" max="10" value="1" required>
            </label>
          </div>
          <label>Full name
            <input id="co-name" name="buyer_name" required maxlength="120" placeholder="Riley Taylor">
          </label>
          <label>Email address
            <input id="co-email" name="buyer_email" type="email" required maxlength="254" placeholder="you@example.com">
          </label>
          <label>Shipping address
            <input id="co-address" name="shipping_address" required maxlength="300" placeholder="1000 Morris Ave, Union, NJ 07083">
          </label>
          <div class="co-payment-box">
            <span class="eyebrow">PAYMENT SIMULATION</span>
            <p class="muted">Demo order only — no real card is charged. Stock updates immediately and appears in Seller Studio &amp; Admin Panel.</p>
          </div>
          <div class="co-total-bar">
            <span>ORDER TOTAL</span>
            <strong id="co-total">$0.00</strong>
          </div>
          <p id="co-error" class="form-error" role="alert"></p>
          <div class="co-actions">
            <button id="co-submit" class="btn-primary full" type="submit">Confirm Purchase →</button>
          </div>
        </form>
      </div>
      <div id="co-receipt-view" hidden>
        <div class="receipt-card">
          <span class="eyebrow status-live-text">ORDER CONFIRMED</span>
          <h3 id="co-receipt-code">IE-000000</h3>
          <p class="muted">Your simulated purchase has been logged and inventory has been updated.</p>
          <dl class="receipt-grid" id="co-receipt-details"></dl>
          <div class="co-actions">
            <a id="co-wardrobe-link" class="btn-primary" href="/wardrobe.html">View in My Wardrobe →</a>
            <button id="co-done" class="btn-outline" type="button">Continue Shopping</button>
          </div>
        </div>
      </div>
    `;
    document.body.append(dialog);

    dialog.querySelector('#co-close').addEventListener('click', () => dialog.close());
    dialog.querySelector('#co-done').addEventListener('click', () => dialog.close());
    dialog.addEventListener('click', (e) => {
      if (e.target === dialog) dialog.close();
    });
    dialog.querySelector('#co-qty').addEventListener('input', updateTotal);
    dialog.querySelector('#co-form').addEventListener('submit', handleSubmit);
    return dialog;
  }

  function renderSizes() {
    const sizes = effectiveSizes(activeItem);
    const wrap = dialog.querySelector('#co-sizes');
    wrap.replaceChildren();
    if (!sizes[activeSize]) {
      activeSize = ['S', 'M', 'L'].find((s) => sizes[s] > 0) || 'M';
    }
    for (const s of ['S', 'M', 'L']) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'size-chip' + (s === activeSize ? ' selected' : '');
      btn.textContent = s;
      btn.disabled = !(sizes[s] > 0);
      btn.title = btn.disabled ? 'Sold out' : sizes[s] + ' in stock';
      btn.addEventListener('click', () => {
        activeSize = s;
        renderSizes();
        updateTotal();
      });
      wrap.append(btn);
    }
    const stock = sizes[activeSize] || 0;
    const qtyInput = dialog.querySelector('#co-qty');
    qtyInput.max = String(Math.max(1, Math.min(10, stock)));
    if (Number(qtyInput.value) > stock && stock > 0) qtyInput.value = String(stock);
    dialog.querySelector('#co-stock-badge').textContent = stock > 0 ? `${stock} in stock (${activeSize})` : 'Sold out';
    dialog.querySelector('#co-submit').disabled = stock <= 0;
  }

  function updateTotal() {
    if (!activeItem) return;
    const qty = Math.max(1, Number(dialog.querySelector('#co-qty').value) || 1);
    dialog.querySelector('#co-total').textContent = money(Number(activeItem.price || 0) * qty);
  }

  async function handleSubmit(event) {
    event.preventDefault();
    const errorEl = dialog.querySelector('#co-error');
    const btn = dialog.querySelector('#co-submit');
    errorEl.textContent = '';
    btn.disabled = true;
    btn.textContent = 'Processing order…';
    try {
      const payload = {
        listing_id: activeItem.listing_id,
        size: activeSize,
        quantity: Number(dialog.querySelector('#co-qty').value) || 1,
        buyer_name: dialog.querySelector('#co-name').value.trim(),
        buyer_email: dialog.querySelector('#co-email').value.trim(),
        shipping_address: dialog.querySelector('#co-address').value.trim(),
      };
      const res = await fetch('/api/orders', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || 'Checkout failed');

      const order = data.order;
      dialog.querySelector('#co-heading').textContent = 'Order Confirmed';
      dialog.querySelector('#co-form-view').hidden = true;
      dialog.querySelector('#co-receipt-view').hidden = false;
      dialog.querySelector('#co-receipt-code').textContent = order.order_code;
      const dl = dialog.querySelector('#co-receipt-details');
      dl.replaceChildren();
      const pairs = [
        ['Item', order.item_name],
        ['Size / Qty', `${order.size} × ${order.quantity}`],
        ['Total Paid (Demo)', money(order.total_price)],
        ['Buyer', `${order.buyer_name} (${order.buyer_email})`],
        ['Ship To', order.shipping_address],
        ['Status', order.status.toUpperCase()],
      ];
      for (const [k, v] of pairs) {
        const dt = document.createElement('dt'); dt.textContent = k;
        const dd = document.createElement('dd'); dd.textContent = v;
        dl.append(dt, dd);
      }
      const wardrobeLink = dialog.querySelector('#co-wardrobe-link');
      if (wardrobeLink) {
        const loggedIn = Boolean(window.FitzAuth?.user);
        wardrobeLink.hidden = !loggedIn;
      }
      if (window.fitzToast) window.fitzToast(`Order ${order.order_code} confirmed`, 'success');
      if (typeof onComplete === 'function') onComplete(data.order, data.item);
    } catch (err) {
      errorEl.textContent = err.message;
      btn.disabled = false;
      btn.textContent = 'Confirm Purchase →';
    }
  }

  async function open(item, { size = 'M', onSuccess = null } = {}) {
    ensureDialog();
    activeItem = item;
    activeSize = ['S', 'M', 'L'].includes(size) ? size : 'M';
    onComplete = onSuccess;

    dialog.querySelector('#co-heading').textContent = 'Complete Purchase';
    dialog.querySelector('#co-form-view').hidden = false;
    dialog.querySelector('#co-receipt-view').hidden = true;
    dialog.querySelector('#co-error').textContent = '';
    const submitBtn = dialog.querySelector('#co-submit');
    submitBtn.textContent = 'Confirm Purchase →';

    const coImg = dialog.querySelector('#co-img');
    coImg.onerror = () => {
      if (coImg.src !== item.image) coImg.src = item.image;
    };
    coImg.src = item.cutout_url || item.image;
    coImg.alt = item.item_name;
    dialog.querySelector('#co-brand').textContent = (item.brand || item.source || 'FITZ').toUpperCase();
    dialog.querySelector('#co-title').textContent = item.item_name;
    dialog.querySelector('#co-unit-price').textContent = money(item.price);
    dialog.querySelector('#co-qty').value = '1';

    const user = (window.FitzAuth && (await window.FitzAuth.ready)) || window.FitzAuth?.user;
    if (user) {
      if (!dialog.querySelector('#co-email').value) dialog.querySelector('#co-email').value = user.email;
      if (!dialog.querySelector('#co-name').value && user.display_name) dialog.querySelector('#co-name').value = user.display_name;
    }

    renderSizes();
    updateTotal();
    dialog.showModal();
  }

  return { open };
})();
