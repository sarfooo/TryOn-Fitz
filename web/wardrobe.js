/**
 * TryOn Fitz — My Wardrobe (saved garments + simulated purchase history).
 */
(() => {
  const $ = (s) => document.querySelector(s);

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function money(n) {
    return '$' + Number(n || 0).toFixed(2);
  }

  async function api(url, options) {
    const res = await fetch(url, options);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Request failed');
    return data;
  }

  async function loadAll() {
    $('#saved-grid').replaceChildren(el('p', 'muted', 'Loading saved garments…'));
    $('#orders-wrap').replaceChildren(el('p', 'muted', 'Loading order history…'));
    try {
      const [wardrobe, orders] = await Promise.all([api('/api/me/wardrobe'), api('/api/me/orders')]);
      renderSaved(wardrobe.items || []);
      renderOrders(orders.orders || []);
    } catch (err) {
      const errBox = el('div', 'empty');
      errBox.append(el('p', 'form-error', 'Could not load wardrobe: ' + err.message));
      const retry = el('button', 'btn-outline btn-sm', 'Retry');
      retry.type = 'button';
      retry.addEventListener('click', loadAll);
      errBox.append(retry);
      $('#saved-grid').replaceChildren(errBox);
      $('#orders-wrap').replaceChildren();
    }
  }

  function renderSaved(entries) {
    $('#saved-count').textContent = `${entries.length} saved`;
    const grid = $('#saved-grid');
    grid.replaceChildren();
    if (!entries.length) {
      const p = el('p', 'empty', 'No saved garments yet. Click "Save to Wardrobe" on any piece in the Shop or Try-On studio.');
      p.style.gridColumn = '1 / -1';
      grid.append(p);
      return;
    }

    for (const entry of entries) {
      const card = el('article', 'item');
      if (!entry.available || !entry.item) {
        const body = el('div', 'item-body');
        body.append(
          el('span', 'eyebrow', 'UNAVAILABLE'),
          el('strong', '', 'No longer available'),
          el('p', 'muted', 'This piece was unpublished or removed by the brand.'),
        );
        const rm = el('button', 'btn-danger btn-sm', 'Remove');
        rm.type = 'button';
        rm.addEventListener('click', async () => {
          await api('/api/me/wardrobe/' + encodeURIComponent(entry.listing_id), { method: 'DELETE' });
          window.fitzToast('Removed from wardrobe', 'info');
          loadAll();
        });
        body.append(rm);
        card.append(body);
        grid.append(card);
        continue;
      }

      const item = entry.item;
      const outfitPieces = (entry.outfit_items || []).filter((p) => p.listing_id !== item.listing_id);
      const outfitTotal = (entry.outfit_items || []).reduce((sum, p) => sum + Number(p.price || 0), 0);
      const open = el('div', 'item-open');
      const img = el('img');
      img.onerror = () => { if (img.src !== item.image) img.src = item.image; };
      img.src = item.cutout_url || item.image;
      img.alt = item.item_name;
      open.append(img, el('span', 'item-badge', (outfitPieces.length ? `FULL LOOK ${outfitPieces.length + 1}PC · ` : '') + (item.brand || 'FITZ')));

      const body = el('div', 'item-body');
      const meta = el('div', 'item-meta');
      meta.append(el('span', '', entry.size ? `Saved size ${entry.size}` : (item.category || 'Apparel')), el('strong', '', money(outfitPieces.length ? outfitTotal : item.price)));
      const title = el('p', '', item.item_name);
      title.style.fontWeight = '700';
      title.style.margin = '8px 0 12px';
      if (outfitPieces.length) {
        const look = el('p', 'muted', `Full look · ${outfitPieces.length + 1} pieces — also: ${outfitPieces.map((p) => p.item_name).join(', ')}`);
        look.style.fontSize = '11px';
        look.style.margin = '-8px 0 10px';
        body.append(meta, title, look);
      } else {
        body.append(meta, title);
      }

      const foot = el('div', 'hero-actions');
      const tryLink = el('a', 'btn-primary btn-sm', outfitPieces.length ? 'Try On Full Look →' : 'Try On →');
      const tryParams = new URLSearchParams({ item: item.listing_id });
      if (entry.size) tryParams.set('size', entry.size);
      if (outfitPieces.length) tryParams.set('layers', outfitPieces.map((p) => p.listing_id).join(','));
      tryLink.href = '/tryon.html?' + tryParams.toString();

      const sizes = item.sizes || { S: 1, M: 1, L: 1 };
      const totalStock = ['S', 'M', 'L'].reduce((acc, k) => acc + Number(sizes[k] || 0), 0);
      const buyBtn = el('button', 'btn-outline btn-sm', totalStock > 0 ? 'Purchase' : 'Sold Out');
      buyBtn.type = 'button';
      buyBtn.disabled = totalStock <= 0;
      buyBtn.addEventListener('click', () => {
        window.FitzCheckout.open(item, {
          size: entry.size || 'M',
          onSuccess: () => loadAll(),
        });
      });

      const rmBtn = el('button', 'btn-ghost btn-sm', 'Remove');
      rmBtn.type = 'button';
      rmBtn.addEventListener('click', async () => {
        await api('/api/me/wardrobe/' + encodeURIComponent(entry.listing_id), { method: 'DELETE' });
        window.fitzToast('Removed from wardrobe', 'info');
        loadAll();
      });

      foot.append(tryLink, buyBtn, rmBtn);
      body.append(foot);
      card.append(open, body);
      grid.append(card);
    }
  }

  function renderOrders(orders) {
    $('#orders-count').textContent = `${orders.length} order${orders.length === 1 ? '' : 's'}`;
    const wrap = $('#orders-wrap');
    wrap.replaceChildren();
    if (!orders.length) {
      wrap.append(el('p', 'empty', 'No purchases yet. Try on any published piece and click Purchase to place a simulated order.'));
      return;
    }
    const tw = el('div', 'table-wrap');
    const table = el('table', 'data-table');
    table.innerHTML = `
      <thead><tr><th>Order</th><th>Garment</th><th>Size / Qty</th><th>Total</th><th>Status</th></tr></thead>
      <tbody></tbody>
    `;
    const tbody = table.querySelector('tbody');
    for (const ord of orders) {
      const tr = el('tr');
      const codeTd = el('td');
      codeTd.append(el('strong', '', ord.order_code), el('br'), el('small', 'muted', (ord.created_at || '').slice(0, 16).replace('T', ' ')));

      const itemTd = el('td');
      const cell = el('div', 'item-cell');
      if (ord.item_image || ord.listing_id) {
        const img = el('img');
        img.loading = 'lazy';
        img.onerror = () => { if (ord.item_image && img.src !== ord.item_image) img.src = ord.item_image; };
        img.src = ord.listing_id ? `/api/cutout/${encodeURIComponent(ord.listing_id)}` : ord.item_image;
        img.alt = '';
        cell.append(img);
      }
      cell.append(el('span', '', ord.item_name));
      itemTd.append(cell);

      const statusTd = el('td');
      const badgeClass = ord.status === 'shipped' || ord.status === 'confirmed' ? 'live' : ord.status === 'cancelled' ? 'danger' : 'warn';
      const badge = el('span', 'status-badge ' + badgeClass);
      badge.append(el('span', 'dot'), document.createTextNode(ord.status));
      statusTd.append(badge);

      tr.append(codeTd, itemTd, el('td', '', `${ord.size} × ${ord.quantity}`), el('td', '', money(ord.total_price)), statusTd);
      tbody.append(tr);
    }
    tw.append(table);
    wrap.append(tw);
  }

  function renderMannequinProfile(user) {
    const emailEl = $('#wardrobe-user-email');
    const wrap = $('#wardrobe-mannequin-options');
    if (!emailEl || !wrap) return;
    emailEl.textContent = `${user.display_name || user.email} · ${user.email}`;
    let current = user.mannequin || 'M';
    const measureNote = () => {
      const m = user.measurements;
      const base = `Mannequin profile set to ${current} — synced with Try-On Studio.`;
      if (m && Object.keys(m).length) {
        return base + ` Body: ${m.height ?? '—'} cm · chest ${m.chest ?? '—'} · waist ${m.waist ?? '—'} · hip ${m.hip ?? '—'} cm.`;
      }
      return base;
    };
    const noteEl = $('#wardrobe-mannequin-note');
    if (noteEl) noteEl.textContent = measureNote();
    const draw = () => {
      wrap.replaceChildren();
      for (const sz of ['S', 'M', 'L']) {
        const b = el('button', 'size-chip' + (sz === current ? ' selected' : ''), sz);
        b.type = 'button';
        b.setAttribute('aria-pressed', String(sz === current));
        b.addEventListener('click', async () => {
          current = sz;
          draw();
          try {
            const res = await api('/api/me/mannequin', {
              method: 'PATCH',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ size: sz }),
            });
            user.mannequin = res.user.mannequin;
            user.measurements = res.user.measurements;
            current = sz;
            $('#wardrobe-mannequin-note').textContent = measureNote();
            if (window.fitzToast) window.fitzToast(`Saved mannequin size ${sz}`, 'success');
          } catch (err) {
            if (window.fitzToast) window.fitzToast(err.message, 'error');
          }
        });
        wrap.append(b);
      }
    };
    draw();
  }

  window.FitzAuth.ready.then((user) => {
    if (!user) {
      $('#wardrobe-gate').hidden = false;
      return;
    }
    $('#wardrobe-content').hidden = false;
    renderMannequinProfile(user);
    loadAll();
  });
})();
