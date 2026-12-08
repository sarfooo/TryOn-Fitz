/**
 * TryOn Fitz — Platform Admin Panel controller (Issued Error edition).
 * Strict admin-only access: platform KPIs, cross-brand catalog moderation,
 * user/role provisioning, order management, and audit trail.
 */
(() => {
  const $ = (s) => document.querySelector(s);

  const state = {
    user: null,
    tab: 'overview',
    overview: null,
    catalog: [],
    users: [],
    orders: [],
    audit: [],
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function money(n) {
    return '$' + Number(n || 0).toFixed(2);
  }

  function stockSummary(item) {
    const s = item.sizes && typeof item.sizes === 'object' ? item.sizes : { S: 1, M: 1, L: 1 };
    return `S:${s.S} M:${s.M} L:${s.L}`;
  }

  async function api(url, options) {
    const res = await fetch(url, options);
    const type = res.headers.get('content-type') || '';
    if (!type.includes('application/json')) throw new Error('Unexpected server response.');
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Request failed');
    return data;
  }

  function switchTab(tab) {
    state.tab = tab;
    document.querySelectorAll('.side-tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
    ['overview', 'catalog', 'users', 'orders'].forEach((name) => {
      const pane = $('#admin-view-' + name);
      if (pane) pane.hidden = name !== tab;
    });
    if (tab === 'overview') loadOverview();
    if (tab === 'catalog') loadCatalog();
    if (tab === 'users') loadUsers();
    if (tab === 'orders') loadOrdersAndAudit();
  }

  async function loadOverview() {
    const data = await api('/api/admin/overview');
    state.overview = data;
    const s = data.summary;
    $('#rail-sellers').textContent = String(s.roles?.seller || 0);
    $('#rail-orders').textContent = String(s.orders_count || 0);
    $('#admin-count-catalog').textContent = String(s.products_total || 0);
    $('#admin-count-users').textContent = String(s.users_total || 0);
    $('#admin-count-orders').textContent = String(s.orders_count || 0);

    const kpis = $('#admin-kpi-grid');
    kpis.replaceChildren();
    const cards = [
      ['TOTAL USERS', String(s.users_total), `${s.roles.admin} admin · ${s.roles.seller} seller · ${s.roles.shopper} shopper`],
      ['LIVE CATALOG', `${s.products_live} / ${s.products_total}`, `${s.low_stock_count} live low-stock`],
      ['TRY-ON SESSIONS', String(s.tryons), `${s.saves} saves · ${s.purchase_clicks} buy clicks`],
      ['GROSS REVENUE', money(s.revenue), `${s.orders_count} active orders (${s.units_sold} units)`],
    ];
    for (const [label, val, sub] of cards) {
      const card = el('div', 'kpi-card');
      card.append(el('span', 'kpi-label', label), el('strong', 'kpi-value', val), el('span', 'kpi-sub', sub));
      kpis.append(card);
    }

    const topWrap = $('#admin-top-items');
    topWrap.replaceChildren();
    const items = data.top_items || [];
    if (!items.length) {
      topWrap.append(el('p', 'empty', 'No catalog items yet.'));
      return;
    }
    const tw = el('div', 'table-wrap');
    const table = el('table', 'data-table');
    table.innerHTML = `
      <thead><tr><th>Garment</th><th>Brand / Source</th><th>Try-Ons</th><th>Purchases</th><th>Revenue</th><th>Status</th></tr></thead>
      <tbody></tbody>
    `;
    const tbody = table.querySelector('tbody');
    for (const item of items) {
      const st = item.analytics || { tryons: 0, purchases: 0, revenue: 0 };
      const tr = el('tr');
      const td1 = el('td');
      const cell = el('div', 'item-cell');
      const img = el('img');
      img.loading = 'lazy';
      img.onerror = () => { if (img.src !== item.image) img.src = item.image; };
      img.src = item.visible ? (item.cutout_url || item.image) : item.image;
      img.alt = '';
      cell.append(img, el('span', '', item.item_name));
      td1.append(cell);

      const statusTd = el('td');
      const badge = el('span', 'status-badge ' + (item.visible ? 'live' : 'draft'));
      badge.append(el('span', 'dot'), document.createTextNode(item.visible ? 'Live' : 'Draft'));
      statusTd.append(badge);

      tr.append(
        td1,
        el('td', '', item.brand || item.source || '—'),
        el('td', '', st.tryons),
        el('td', '', st.purchases),
        el('td', '', money(st.revenue)),
        statusTd,
      );
      tbody.append(tr);
    }
    tw.append(table);
    topWrap.append(tw);

    // Recent Orders on Overview
    const ovOrders = $('#admin-overview-orders');
    ovOrders.replaceChildren();
    const recentOrders = data.recent_orders || [];
    if (!recentOrders.length) {
      ovOrders.append(el('p', 'empty', 'No customer purchases yet.'));
    } else {
      const otw = el('div', 'table-wrap');
      const ot = el('table', 'data-table');
      ot.innerHTML = '<thead><tr><th>Order</th><th>Item</th><th>Total</th><th>Status</th></tr></thead><tbody></tbody>';
      const otb = ot.querySelector('tbody');
      for (const o of recentOrders.slice(0, 5)) {
        const tr = el('tr');
        const b = el('span', 'status-badge ' + (o.status === 'cancelled' ? 'danger' : o.status === 'shipped' || o.status === 'confirmed' ? 'live' : 'warn'));
        b.textContent = o.status.toUpperCase();
        const stTd = el('td'); stTd.append(b);
        tr.append(el('td', '', o.order_code), el('td', '', `${o.item_name} (${o.size})`), el('td', '', money(o.total_price)), stTd);
        otb.append(tr);
      }
      otw.append(ot);
      ovOrders.append(otw);
    }

    // Recent Audit Events on Overview
    const ovAudit = $('#admin-overview-audit');
    ovAudit.replaceChildren();
    const recentAudit = data.recent_audit || [];
    if (!recentAudit.length) {
      ovAudit.append(el('p', 'empty', 'No audit events recorded yet.'));
    } else {
      const atw = el('div', 'table-wrap');
      const at = el('table', 'data-table');
      at.innerHTML = '<thead><tr><th>Action</th><th>Actor</th><th>Detail</th></tr></thead><tbody></tbody>';
      const atb = at.querySelector('tbody');
      for (const a of recentAudit.slice(0, 6)) {
        const tr = el('tr');
        const b = el('span', 'status-badge ' + (a.action === 'access.denied' ? 'danger' : a.action.startsWith('order.') ? 'live' : ''));
        b.textContent = a.action;
        const aTd = el('td'); aTd.append(b);
        tr.append(aTd, el('td', 'muted', a.actor_email || a.actor_role), el('td', '', a.detail || a.target_id || '—'));
        atb.append(tr);
      }
      atw.append(at);
      ovAudit.append(atw);
    }
  }

  async function loadCatalog() {
    const data = await api('/api/admin/catalog');
    state.catalog = data.items || [];
    $('#admin-count-catalog').textContent = String(state.catalog.length);
    renderCatalogTable();
  }

  function renderCatalogTable() {
    const query = ($('#admin-catalog-search').value || '').trim().toLowerCase();
    const filter = $('#admin-catalog-filter').value;
    const wrap = $('#admin-catalog-table');
    wrap.replaceChildren();

    const rows = state.catalog.filter((item) => {
      if (filter === 'live' && !item.visible) return false;
      if (filter === 'draft' && item.visible) return false;
      if (filter === 'brand' && item.source === 'Grailed') return false;
      if (filter === 'grailed' && item.source !== 'Grailed') return false;
      if (!query) return true;
      return `${item.item_name} ${item.brand || ''} ${item.owner_email || ''} ${item.source || ''} ${item.listing_id}`.toLowerCase().includes(query);
    });

    if (!rows.length) {
      wrap.append(el('p', 'empty', 'No catalog items match your filter.'));
      return;
    }

    const tw = el('div', 'table-wrap');
    const table = el('table', 'data-table');
    table.innerHTML = `
      <thead><tr><th>Garment</th><th>Owner / Brand</th><th>Price</th><th>Stock</th><th>Status</th><th>Actions</th></tr></thead>
      <tbody></tbody>
    `;
    const tbody = table.querySelector('tbody');
    for (const item of rows) {
      const tr = el('tr');
      const td1 = el('td');
      const cell = el('div', 'item-cell');
      const img = el('img');
      img.loading = 'lazy';
      img.onerror = () => { if (img.src !== item.image) img.src = item.image; };
      img.src = item.visible ? (item.cutout_url || item.image) : item.image;
      img.alt = '';
      cell.append(img, el('span', '', item.item_name));
      td1.append(cell);

      const ownerTd = el('td');
      ownerTd.append(
        el('strong', '', item.brand || item.source || 'Catalog'),
        el('br'),
        el('small', 'muted', item.owner_email || (item.source === 'Grailed' ? 'Grailed Seed' : 'Platform')),
      );

      const statusTd = el('td');
      const badge = el('span', 'status-badge ' + (item.visible ? 'live' : 'draft'));
      badge.append(el('span', 'dot'), document.createTextNode(item.visible ? 'Live' : 'Draft'));
      statusTd.append(badge);

      const actTd = el('td');
      const btns = el('div', 'hero-actions');

      const tog = el('button', 'btn-outline btn-sm', item.visible ? 'Hide' : 'Publish');
      tog.type = 'button';
      tog.addEventListener('click', async () => {
        try {
          const res = await api('/api/admin/items/' + encodeURIComponent(item.listing_id), {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ visible: !item.visible }),
          });
          Object.assign(item, res.item);
          window.fitzToast(item.visible ? 'Published item' : 'Hidden from shop', 'success');
          renderCatalogTable();
        } catch (err) {
          window.fitzToast(err.message, 'error');
        }
      });

      const editLink = el('a', 'btn-ghost btn-sm', 'Studio ↗');
      editLink.href = '/seller.html?item=' + encodeURIComponent(item.listing_id);

      const del = el('button', 'btn-danger btn-sm', 'Delete');
      del.type = 'button';
      del.addEventListener('click', async () => {
        if (!confirm(`Permanently delete "${item.item_name}"?`)) return;
        try {
          await api('/api/admin/items/' + encodeURIComponent(item.listing_id), { method: 'DELETE' });
          window.fitzToast('Deleted item', 'success');
          await loadCatalog();
        } catch (err) {
          window.fitzToast(err.message, 'error');
        }
      });

      btns.append(tog, editLink, del);
      actTd.append(btns);

      tr.append(td1, ownerTd, el('td', '', money(item.price)), el('td', '', stockSummary(item)), statusTd, actTd);
      tbody.append(tr);
    }
    tw.append(table);
    wrap.append(tw);
  }

  async function loadUsers() {
    const data = await api('/api/admin/users');
    state.users = data.users || [];
    $('#admin-count-users').textContent = String(state.users.length);
    renderUsersTable();
  }

  function renderUsersTable() {
    const wrap = $('#admin-users-table');
    wrap.replaceChildren();
    const tw = el('div', 'table-wrap');
    const table = el('table', 'data-table');
    table.innerHTML = `
      <thead><tr><th>Account</th><th>Brand</th><th>Role</th><th>Activity</th><th>Actions</th></tr></thead>
      <tbody></tbody>
    `;
    const tbody = table.querySelector('tbody');
    for (const u of state.users) {
      const tr = el('tr');
      const accTd = el('td');
      accTd.append(
        el('strong', '', u.email),
        el('br'),
        el('small', 'muted', `${u.display_name || 'No display name'} · mannequin ${u.mannequin}`),
      );

      const brandTd = el('td', '', u.brand_name || '—');

      const roleTd = el('td');
      const roleSel = el('select', 'inline-select');
      roleSel.disabled = u.id === state.user.id;
      if (roleSel.disabled) roleSel.title = 'Cannot change your own active admin role';
      for (const r of ['shopper', 'seller', 'admin']) {
        const opt = el('option', '', r.toUpperCase());
        opt.value = r;
        if (r === u.role) opt.selected = true;
        roleSel.append(opt);
      }
      roleSel.addEventListener('change', async () => {
        try {
          const res = await api('/api/admin/users/' + u.id, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ role: roleSel.value }),
          });
          u.role = res.user.role;
          window.fitzToast(`${u.email} → ${u.role.toUpperCase()}`, 'success');
        } catch (err) {
          window.fitzToast(err.message, 'error');
          roleSel.value = u.role;
        }
      });
      roleTd.append(roleSel);

      const actInfo = el('td', '', `${u.product_count || 0} products · ${u.order_count || 0} orders`);

      const delTd = el('td');
      const delBtn = el('button', 'btn-danger btn-sm', 'Delete');
      delBtn.type = 'button';
      delBtn.disabled = u.id === state.user.id;
      delBtn.title = delBtn.disabled ? 'Cannot delete active session account' : 'Delete user';
      delBtn.addEventListener('click', async () => {
        if (!confirm(`Delete account ${u.email}?`)) return;
        try {
          await api('/api/admin/users/' + u.id, { method: 'DELETE' });
          window.fitzToast(`Deleted ${u.email}`, 'success');
          await loadUsers();
        } catch (err) {
          window.fitzToast(err.message, 'error');
        }
      });
      delTd.append(delBtn);

      tr.append(accTd, brandTd, roleTd, actInfo, delTd);
      tbody.append(tr);
    }
    tw.append(table);
    wrap.append(tw);
  }

  async function loadOrdersAndAudit() {
    const [ordRes, audRes] = await Promise.all([api('/api/admin/orders'), api('/api/admin/audit?limit=80')]);
    state.orders = ordRes.orders || [];
    state.audit = audRes.entries || [];
    $('#admin-count-orders').textContent = String(state.orders.length);
    renderOrdersTable();
    renderAuditTable();
  }

  function renderOrdersTable() {
    const wrap = $('#admin-orders-table');
    wrap.replaceChildren();
    if (!state.orders.length) {
      wrap.append(el('p', 'empty', 'No platform orders yet.'));
      return;
    }
    const tw = el('div', 'table-wrap');
    const table = el('table', 'data-table');
    table.innerHTML = `
      <thead><tr><th>Order</th><th>Item</th><th>Size / Qty</th><th>Buyer</th><th>Total</th><th>Status</th></tr></thead>
      <tbody></tbody>
    `;
    const tbody = table.querySelector('tbody');
    for (const ord of state.orders) {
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

      const buyerTd = el('td');
      buyerTd.append(el('strong', '', ord.buyer_name), el('br'), el('small', 'muted', ord.buyer_email));

      const statusTd = el('td');
      const allowedNext = {
        confirmed: ['confirmed', 'processing', 'shipped', 'cancelled'],
        processing: ['processing', 'shipped', 'cancelled'],
        shipped: ['shipped'],
        cancelled: ['cancelled'],
      }[ord.status] || [ord.status];

      if (allowedNext.length <= 1) {
        const badge = el('span', 'status-badge ' + (ord.status === 'shipped' ? 'live' : 'danger'));
        badge.append(el('span', 'dot'), document.createTextNode(ord.status.toUpperCase()));
        statusTd.append(badge);
      } else {
        const sel = el('select', 'inline-select');
        for (const st of allowedNext) {
          const opt = el('option', '', st.toUpperCase());
          opt.value = st;
          if (st === ord.status) opt.selected = true;
          sel.append(opt);
        }
        sel.addEventListener('change', async () => {
          try {
            const res = await api('/api/admin/orders/' + encodeURIComponent(ord.id), {
              method: 'PATCH',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ status: sel.value }),
            });
            ord.status = res.order.status;
            window.fitzToast(`Order ${ord.order_code} → ${ord.status.toUpperCase()}`, 'success');
            await loadOrdersAndAudit();
          } catch (err) {
            window.fitzToast(err.message, 'error');
            sel.value = ord.status;
          }
        });
        statusTd.append(sel);
      }

      tr.append(codeTd, itemTd, el('td', '', `${ord.size} × ${ord.quantity}`), buyerTd, el('td', '', money(ord.total_price)), statusTd);
      tbody.append(tr);
    }
    tw.append(table);
    wrap.append(tw);
  }

  function renderAuditTable() {
    const wrap = $('#admin-audit-table');
    wrap.replaceChildren();
    if (!state.audit.length) {
      wrap.append(el('p', 'empty', 'No audit events recorded yet.'));
      return;
    }
    const tw = el('div', 'table-wrap');
    const table = el('table', 'data-table');
    table.innerHTML = `
      <thead><tr><th>Timestamp</th><th>Actor</th><th>Action</th><th>Target</th><th>Detail</th></tr></thead>
      <tbody></tbody>
    `;
    const tbody = table.querySelector('tbody');
    for (const row of state.audit) {
      const tr = el('tr');
      const actionBadge = el('span', 'status-badge ' + (row.action === 'access.denied' ? 'danger' : row.action.startsWith('order.') ? 'live' : ''));
      actionBadge.textContent = row.action;
      const actTd = el('td');
      actTd.append(actionBadge);

      tr.append(
        el('td', 'muted', (row.created_at || '').slice(0, 19).replace('T', ' ')),
        el('td', '', row.actor_email ? `${row.actor_email} (${row.actor_role})` : row.actor_role),
        actTd,
        el('td', 'muted', row.target_id || '—'),
        el('td', '', row.detail || '—'),
      );
      tbody.append(tr);
    }
    tw.append(table);
    wrap.append(tw);
  }

  /* ---------- Event Wiring ---------- */

  document.querySelectorAll('.side-tab').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  });

  $('#admin-catalog-search').addEventListener('input', renderCatalogTable);
  $('#admin-catalog-filter').addEventListener('change', renderCatalogTable);
  $('#admin-refresh-orders').addEventListener('click', loadOrdersAndAudit);

  $('#admin-import-btn').addEventListener('click', async () => {
    if (!confirm('Import fresh Grailed listings into your Draft archive? Existing live items are preserved.')) return;
    const btn = $('#admin-import-btn');
    btn.disabled = true;
    btn.textContent = 'Importing…';
    try {
      const res = await api('/api/admin/import', { method: 'POST' });
      window.fitzToast(`Imported ${res.imported} Grailed listings`, 'success');
      await loadOverview();
      if (state.tab === 'catalog') await loadCatalog();
    } catch (err) {
      window.fitzToast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = 'Import Grailed Seed';
    }
  });

  $('#admin-create-user-form').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const form = ev.currentTarget;
    const btn = form.querySelector('button[type="submit"]');
    btn.disabled = true;
    try {
      const body = Object.fromEntries(new FormData(form));
      const res = await api('/api/admin/users', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      form.reset();
      window.fitzToast(`Created ${res.user.email} (${res.user.role})`, 'success');
      await loadUsers();
    } catch (err) {
      window.fitzToast(err.message, 'error');
    } finally {
      btn.disabled = false;
    }
  });

  /* ---------- Init ---------- */

  async function init() {
    const user = await window.FitzAuth.ready;
    state.user = user;
    if (!user || user.role !== 'admin') {
      $('#admin-gate').hidden = false;
      if (user) {
        $('#admin-gate-title').textContent = 'Insufficient Clearance';
        $('#admin-gate-copy').textContent = `Signed in as ${user.email} (${user.role.toUpperCase()}). The Admin Panel requires Platform Admin clearance.`;
      }
      return;
    }
    $('#admin-workspace').hidden = false;
    $('#admin-studio-link').hidden = false;
    $('#admin-import-btn').hidden = false;
    $('#admin-email').textContent = user.email;
    await loadOverview();
  }

  init().catch((err) => window.fitzToast(err.message, 'error'));
})();
