/**
 * TryOn Fitz — Seller Studio controller (Issued Error edition).
 * Supports Seller & Admin roles: full CRUD, explicit save state, drag-and-drop cutout preview,
 * order fulfillment, and sortable try-on/purchase analytics.
 */
(() => {
  const $ = (s) => document.querySelector(s);
  const CATEGORIES = ['Top', 'Outerwear', 'Bottom', 'Dress', 'Footwear', 'Accessory', 'Clothing'];

  const state = {
    user: null,
    tab: 'inventory',
    items: [],
    orders: [],
    analyticsSummary: null,
    selectedId: null,
    statusFilter: 'all',
    sortKey: 'tryons',
    sortDir: -1,
    dirty: false,
    rawImage: null,
    processedImage: null,
    cutoutConfidence: null,
    previewMode: 'cutout',
    previewTimer: null,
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

  function effectiveSizes(item) {
    if (item && item.sizes && typeof item.sizes === 'object') return item.sizes;
    return { S: 1, M: 1, L: 1 };
  }

  function totalStock(item) {
    const s = effectiveSizes(item);
    return Number(s.S || 0) + Number(s.M || 0) + Number(s.L || 0);
  }

  function itemById() {
    return state.items.find((i) => i.listing_id === state.selectedId) || null;
  }

  async function api(url, options) {
    const res = await fetch(url, options);
    const type = res.headers.get('content-type') || '';
    if (!type.includes('application/json')) throw new Error('Unexpected server response. Please refresh.');
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Request failed');
    return data;
  }

  function switchTab(tab) {
    state.tab = tab;
    document.querySelectorAll('.side-tab').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.tab === tab);
    });
    ['inventory', 'create', 'orders', 'analytics'].forEach((name) => {
      const panel = $('#view-' + name);
      if (panel) panel.hidden = name !== tab;
    });
    if (tab === 'orders') loadOrders();
    if (tab === 'analytics') loadAnalytics();
  }

  function updateRailCounters() {
    const live = state.items.filter((i) => i.visible).length;
    const units = state.items.reduce((sum, i) => sum + totalStock(i), 0);
    $('#tab-count-inventory').textContent = String(state.items.length);
    $('#tab-count-orders').textContent = String(state.orders.length);
    $('#rail-live-count').textContent = String(live);
    $('#rail-stock-count').textContent = String(units);
  }

  async function loadCatalog() {
    const data = await api('/api/seller/catalog');
    state.items = data.items || [];
    if (!itemById()) {
      state.selectedId = state.items[0]?.listing_id || null;
    }
    state.dirty = false;
    updateRailCounters();
    renderInventoryList();
    renderInspector();
  }

  async function loadOrders() {
    try {
      const data = await api('/api/seller/orders');
      state.orders = data.orders || [];
      updateRailCounters();
      renderOrders();
    } catch (err) {
      window.fitzToast(err.message, 'error');
    }
  }

  async function loadAnalytics() {
    try {
      const data = await api('/api/seller/analytics');
      state.analyticsSummary = data.summary;
      state.items = data.items || state.items;
      renderAnalytics();
    } catch (err) {
      window.fitzToast(err.message, 'error');
    }
  }

  function renderInventoryList() {
    const filter = ($('#seller-filter').value || '').trim().toLowerCase();
    const list = $('#seller-items');
    list.replaceChildren();

    const filtered = state.items.filter((item) => {
      if (state.statusFilter === 'live' && !item.visible) return false;
      if (state.statusFilter === 'draft' && item.visible) return false;
      if (state.statusFilter === 'low' && totalStock(item) > 2) return false;
      if (!filter) return true;
      return `${item.item_name} ${item.brand || ''} ${item.category || ''} ${item.listing_id}`.toLowerCase().includes(filter);
    });

    if (!filtered.length) {
      const empty = el('div', 'editor-empty');
      empty.style.padding = '36px 16px';
      empty.append(
        el('p', 'muted', state.items.length ? 'No matching garments.' : 'No garments uploaded yet.'),
      );
      if (!state.items.length) {
        const cta = el('button', 'btn-primary btn-sm', '+ Upload First Garment');
        cta.type = 'button';
        cta.addEventListener('click', () => switchTab('create'));
        empty.append(cta);
      }
      list.append(empty);
      return;
    }

    for (const item of filtered) {
      const row = el('div', 'inventory-row' + (item.listing_id === state.selectedId ? ' selected' : ''));
      const sel = el('button', 'inventory-select');
      sel.type = 'button';
      const img = el('img');
      img.loading = 'lazy';
      img.onerror = () => { if (img.src !== item.image) img.src = item.image; };
      img.src = item.visible ? (item.cutout_url || item.image) : item.image;
      img.alt = '';
      const info = el('span', 'inventory-info');
      const units = totalStock(item);
      const subRow = el('small');
      const dot = el('span', 'live-dot' + (item.visible ? ' is-live' : ''));
      subRow.append(dot, document.createTextNode(`${item.visible ? 'LIVE' : 'DRAFT'} · ${money(item.price)} · ${units} qty`));
      info.append(el('strong', '', item.item_name), subRow);
      sel.append(img, info);
      sel.addEventListener('click', () => {
        if (item.listing_id === state.selectedId) return;
        if (state.dirty && !window.confirm('Discard unsaved edits to the current product?')) return;
        state.selectedId = item.listing_id;
        state.dirty = false;
        renderInventoryList();
        renderInspector();
      });

      row.append(sel);
      list.append(row);
    }
  }

  function renderInspector() {
    const root = $('#seller-editor');
    root.replaceChildren();
    const item = itemById();

    if (!item) {
      const empty = el('div', 'editor-empty');
      empty.append(
        el('span', 'eyebrow', 'PRODUCT INSPECTOR'),
        el('h3', '', state.items.length ? 'Select a garment' : 'Your brand rack is empty'),
        el('p', 'muted', state.items.length ? 'Choose an item on the left to inspect and edit.' : 'Upload your first piece to test it live in the Try-On studio and checkout flow.'),
      );
      const cta = el('button', 'btn-primary', '+ Upload Garment');
      cta.type = 'button';
      cta.addEventListener('click', () => switchTab('create'));
      empty.append(cta);
      root.append(empty);
      return;
    }

    const sizes = effectiveSizes(item);
    const stats = item.analytics || { tryons: 0, saves: 0, purchase_clicks: 0, purchases: 0, revenue: 0 };

    // Header
    const head = el('div', 'editor-header');
    const titleBox = el('div');
    const brandMeta = (item.brand || item.source || 'BRAND').toUpperCase() + ' // ' + item.listing_id;
    titleBox.append(el('span', 'eyebrow', brandMeta), el('h3', '', item.item_name));
    const statLine = el(
      'small',
      'muted',
      `${stats.tryons} try-ons · ${stats.saves} saves · ${stats.purchases} purchases · ${money(stats.revenue)} rev`,
    );
    titleBox.append(statLine);

    const actions = el('div', 'editor-header-actions');
    if (item.visible) {
      const tryLink = el('a', 'btn-outline btn-sm', 'Try On ↗');
      tryLink.href = '/tryon.html?item=' + encodeURIComponent(item.listing_id);
      actions.append(tryLink);
    }
    const delBtn = el('button', 'btn-danger btn-sm', 'Delete');
    delBtn.type = 'button';
    delBtn.addEventListener('click', async () => {
      if (!confirm(`Delete "${item.item_name}" permanently? Historical order & analytics records are preserved.`)) return;
      try {
        await api('/api/seller/items/' + encodeURIComponent(item.listing_id), { method: 'DELETE' });
        window.fitzToast(`Deleted "${item.item_name}"`, 'success');
        state.selectedId = null;
        await loadCatalog();
      } catch (err) {
        window.fitzToast(err.message, 'error');
      }
    });
    actions.append(delBtn);
    head.append(titleBox, actions);
    root.append(head);

    // Publish bar (immediate toggle)
    const pubBar = el('div', 'publish-bar' + (item.visible ? ' is-live' : ''));
    const pubText = el('div');
    pubText.append(
      el('strong', '', item.visible ? 'LIVE IN SHOP & TRY-ON' : 'HIDDEN DRAFT'),
      el('small', '', item.visible ? 'Shoppers can browse, try on, and purchase this piece.' : 'Only visible in Seller Studio & Admin Panel.'),
    );
    const pubBtn = el('button', item.visible ? 'btn-outline btn-sm' : 'btn-primary btn-sm', item.visible ? 'Unpublish' : 'Publish Live');
    pubBtn.type = 'button';
    pubBtn.addEventListener('click', async () => {
      pubBtn.disabled = true;
      try {
        const res = await api('/api/seller/items/' + encodeURIComponent(item.listing_id), {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ visible: !item.visible }),
        });
        Object.assign(item, res.item);
        window.fitzToast(item.visible ? 'Published to live shop' : 'Moved to drafts', 'success');
        updateRailCounters();
        renderInventoryList();
        renderInspector();
      } catch (err) {
        window.fitzToast(err.message, 'error');
        pubBtn.disabled = false;
      }
    });
    pubBar.append(pubText, pubBtn);
    root.append(pubBar);

    // Explicit Save Form (no blur-jump re-renders!)
    const form = el('form', 'form-stack');

    const nameInput = el('input');
    nameInput.name = 'item_name';
    nameInput.required = true;
    nameInput.maxLength = 160;
    nameInput.value = item.item_name || '';
    const nameLabel = el('label', '', 'Display Name');
    nameLabel.append(nameInput);

    const row1 = el('div', 'form-grid-2');
    const brandInput = el('input');
    brandInput.name = 'brand';
    brandInput.maxLength = 80;
    brandInput.value = item.brand || (item.source === 'Grailed' ? 'Grailed Archive' : '');
    const brandLabel = el('label', '', 'Brand');
    brandLabel.append(brandInput);

    const priceInput = el('input');
    priceInput.name = 'price';
    priceInput.type = 'number';
    priceInput.min = '0';
    priceInput.max = '100000';
    priceInput.step = '0.01';
    priceInput.required = true;
    priceInput.value = Number(item.price || 0).toFixed(2);
    const priceLabel = el('label', '', 'Price (USD)');
    priceLabel.append(priceInput);
    row1.append(brandLabel, priceLabel);

    const row2 = el('div', 'form-grid-2');
    const catSelect = el('select');
    catSelect.name = 'category';
    const currentCat = item.category_class || item.category || 'Top';
    const catChoices = CATEGORIES.includes(currentCat) ? CATEGORIES : [currentCat, ...CATEGORIES];
    for (const c of catChoices) {
      const opt = el('option', '', c);
      opt.value = c;
      if (c === currentCat) opt.selected = true;
      catSelect.append(opt);
    }
    const catLabel = el('label', '', 'Category');
    catLabel.append(catSelect);

    const colorInput = el('input');
    colorInput.name = 'color';
    colorInput.maxLength = 40;
    colorInput.placeholder = 'e.g. Washed Black';
    colorInput.value = item.color || '';
    const colorLabel = el('label', '', 'Colorway');
    colorLabel.append(colorInput);
    row2.append(catLabel, colorLabel);

    const descInput = el('textarea');
    descInput.name = 'description';
    descInput.maxLength = 600;
    descInput.placeholder = 'Fabric weight, silhouette, fit guidance…';
    descInput.value = item.description || '';
    const descLabel = el('label', '', 'Description');
    descLabel.append(descInput);

    const storeInput = el('input');
    storeInput.name = 'store_url';
    storeInput.type = 'url';
    storeInput.placeholder = 'https://issuederror.com/products/... (optional)';
    storeInput.value = item.store_url || '';
    const storeLabel = el('label', '', 'External Brand Store URL (optional)');
    storeLabel.append(storeInput);

    // Garment measurements (cm) — optional; surfaced on the public Try-On page
    const measWrap = el('div');
    measWrap.append(el('span', 'eyebrow', 'GARMENT MEASUREMENTS (CM, OPTIONAL)'));
    const measGrid = el('div', 'form-grid-3');
    const measInputs = {};
    const existingMeas = item.measurements && typeof item.measurements === 'object' ? item.measurements : {};
    for (const [key, label] of [['length', 'Length'], ['chest', 'Chest (flat)'], ['waist', 'Waist (flat)']]) {
      const lbl = el('label', '', label);
      const inp = el('input');
      inp.type = 'number';
      inp.min = '0';
      inp.max = '500';
      inp.step = '0.5';
      inp.placeholder = 'cm';
      inp.value = existingMeas[key] == null ? '' : String(existingMeas[key]);
      measInputs[key] = inp;
      lbl.append(inp);
      measGrid.append(lbl);
    }
    measWrap.append(measGrid);

    // Stock grid (works for ALL items — brand uploads AND Grailed!)
    const stockWrap = el('div');
    stockWrap.append(el('span', 'eyebrow', 'INVENTORY BY SIZE (S / M / L)'));
    const stockGrid = el('div', 'form-grid-3');
    const sizeInputs = {};
    for (const s of ['S', 'M', 'L']) {
      const lbl = el('label', '', `Size ${s}`);
      const inp = el('input');
      inp.type = 'number';
      inp.min = '0';
      inp.max = '100000';
      inp.step = '1';
      inp.value = String(sizes[s] ?? 0);
      sizeInputs[s] = inp;
      lbl.append(inp);
      stockGrid.append(lbl);
    }
    stockWrap.append(stockGrid);

    // Save Bar
    const saveBar = el('div', 'save-bar');
    const dirtyNote = el('span', 'muted', 'All changes saved');
    const saveBtn = el('button', 'btn-primary btn-sm', 'Save Changes');
    saveBtn.type = 'submit';
    saveBtn.disabled = true;
    saveBar.append(dirtyNote, saveBtn);

    const markDirty = () => {
      state.dirty = true;
      dirtyNote.className = 'dirty-note';
      dirtyNote.textContent = 'Unsaved edits';
      saveBtn.disabled = false;
    };

    form.append(nameLabel, row1, row2, descLabel, storeLabel, measWrap, stockWrap, saveBar);
    form.addEventListener('input', markDirty);
    form.addEventListener('change', markDirty);
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      saveBtn.disabled = true;
      saveBtn.textContent = 'Saving…';
      try {
        const meas = {};
        for (const [key, inp] of Object.entries(measInputs)) {
          const raw = inp.value.trim();
          if (raw !== '') meas[key] = Number(raw);
        }
        const changes = {
          item_name: nameInput.value.trim(),
          brand: brandInput.value.trim(),
          price: Number(priceInput.value),
          category: catSelect.value,
          color: colorInput.value.trim(),
          description: descInput.value.trim(),
          store_url: storeInput.value.trim(),
          measurements: Object.keys(meas).length ? meas : null,
          sizes: {
            S: Number(sizeInputs.S.value),
            M: Number(sizeInputs.M.value),
            L: Number(sizeInputs.L.value),
          },
        };
        const res = await api('/api/seller/items/' + encodeURIComponent(item.listing_id), {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(changes),
        });
        Object.assign(item, res.item);
        state.dirty = false;
        window.fitzToast(`Saved "${item.item_name}"`, 'success');
        updateRailCounters();
        renderInventoryList();
        renderInspector();
      } catch (err) {
        window.fitzToast(err.message, 'error');
        saveBtn.disabled = false;
        saveBtn.textContent = 'Save Changes';
      }
    });
    root.append(form);

    // Source metadata only if actually a Grailed import
    if (item.source === 'Grailed' && item.product_url) {
      const meta = el('p', 'muted', '');
      meta.style.marginTop = '12px';
      const link = el('a', '', 'View original Grailed listing ↗');
      link.href = item.product_url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.style.textDecoration = 'underline';
      meta.append(`Grailed import · original $${Number(item.grailed_price || 0).toFixed(2)} · `, link);
      root.append(meta);
    }

    // Gallery Section
    const galSection = el('div', 'editor-section');
    galSection.append(
      el('span', 'eyebrow', `GARMENT GALLERY (${(item.images || []).length} / 12)`),
    );
    const coverBox = el('div', 'editor-main-photo');
    const coverImg = el('img');
    coverImg.onerror = () => { if (coverImg.src !== item.image) coverImg.src = item.image; };
    coverImg.src = item.cutout_url || item.image;
    coverImg.alt = item.item_name;
    coverBox.append(coverImg, el('span', '', 'COVER CUTOUT PREVIEW'));
    galSection.append(coverBox);

    const gallery = el('div', 'editor-gallery');
    (item.images || []).forEach((url, idx) => {
      const tile = el('div', 'editor-photo');
      const img = el('img');
      img.src = url;
      img.alt = `Photo ${idx + 1}`;
      const ctrls = el('div', 'editor-photo-controls');
      const leftBtn = el('button', '', '←');
      leftBtn.type = 'button';
      leftBtn.title = 'Move earlier (make cover)';
      leftBtn.disabled = idx === 0;
      leftBtn.addEventListener('click', async () => {
        const imgs = [...item.images];
        [imgs[idx - 1], imgs[idx]] = [imgs[idx], imgs[idx - 1]];
        try {
          const res = await api('/api/seller/items/' + encodeURIComponent(item.listing_id), {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ images: imgs }),
          });
          Object.assign(item, res.item);
          renderInventoryList();
          renderInspector();
        } catch (err) {
          window.fitzToast(err.message, 'error');
        }
      });

      const rmBtn = el('button', '', '×');
      rmBtn.type = 'button';
      rmBtn.title = 'Remove photo';
      rmBtn.disabled = (item.images || []).length <= 1;
      rmBtn.addEventListener('click', async () => {
        const imgs = item.images.filter((_, pos) => pos !== idx);
        try {
          const res = await api('/api/seller/items/' + encodeURIComponent(item.listing_id), {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ images: imgs }),
          });
          Object.assign(item, res.item);
          renderInventoryList();
          renderInspector();
        } catch (err) {
          window.fitzToast(err.message, 'error');
        }
      });

      ctrls.append(leftBtn, rmBtn);
      tile.append(img, ctrls);
      gallery.append(tile);
    });
    galSection.append(gallery);

    const galActions = el('div', 'gallery-actions');
    const cleanCoverBtn = el('button', 'btn-outline btn-sm', 'Bake Clean Cutout Cover');
    cleanCoverBtn.type = 'button';
    cleanCoverBtn.addEventListener('click', async () => {
      cleanCoverBtn.disabled = true;
      cleanCoverBtn.textContent = 'Cutting out…';
      try {
        const res = await api('/api/seller/items/' + encodeURIComponent(item.listing_id) + '/clean-cover', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ tolerance: 40 }),
        });
        Object.assign(item, res.item);
        window.fitzToast(`Baked clean cover (${res.processor}, ${res.confidence} confidence)`, 'success');
        renderInventoryList();
        renderInspector();
      } catch (err) {
        window.fitzToast(err.message, 'error');
        cleanCoverBtn.disabled = false;
        cleanCoverBtn.textContent = 'Bake Clean Cutout Cover';
      }
    });
    galActions.append(cleanCoverBtn);

    const uploadLabel = el('label', 'btn-outline btn-sm', 'Upload Photo (Auto-Clean) +');
    uploadLabel.style.cursor = 'pointer';
    const fileInput = el('input');
    fileInput.type = 'file';
    fileInput.accept = 'image/png,image/jpeg,image/webp';
    fileInput.hidden = true;
    fileInput.addEventListener('change', async () => {
      const file = fileInput.files[0];
      if (!file) return;
      if (file.size > 5 * 1024 * 1024) return window.fitzToast('Photo must be under 5 MB', 'error');
      try {
        const raw = await readFileAsDataUrl(file);
        const res = await api('/api/seller/items/' + encodeURIComponent(item.listing_id) + '/upload', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ image: raw, remove_bg: true }),
        });
        Object.assign(item, res.item);
        window.fitzToast('Uploaded cleaned photo to gallery', 'success');
        renderInventoryList();
        renderInspector();
      } catch (err) {
        window.fitzToast(err.message, 'error');
      } finally {
        fileInput.value = '';
      }
    });
    uploadLabel.append(fileInput);
    galActions.append(uploadLabel);

    if (/^\d+$/.test(item.listing_id)) {
      const fetchBtn = el('button', 'btn-outline btn-sm', 'Fetch Grailed Photos ↗');
      fetchBtn.type = 'button';
      fetchBtn.addEventListener('click', async () => {
        fetchBtn.disabled = true;
        try {
          const res = await api('/api/seller/items/' + encodeURIComponent(item.listing_id) + '/fetch-photos', { method: 'POST' });
          Object.assign(item, res.item);
          window.fitzToast(`Loaded ${item.images.length} photos`, 'success');
          renderInspector();
        } catch (err) {
          window.fitzToast(err.message, 'error');
          fetchBtn.disabled = false;
        }
      });
      galActions.append(fetchBtn);
    }
    galSection.append(galActions);

    const urlForm = el('form', 'add-photo');
    const urlInp = el('input');
    urlInp.type = 'url';
    urlInp.required = true;
    urlInp.placeholder = 'Or paste an HTTPS garment photo URL…';
    const urlBtn = el('button', 'btn-outline btn-sm', 'Add URL');
    urlBtn.type = 'submit';
    urlForm.append(urlInp, urlBtn);
    urlForm.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      try {
        const res = await api('/api/seller/items/' + encodeURIComponent(item.listing_id), {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ images: [...item.images, urlInp.value.trim()] }),
        });
        Object.assign(item, res.item);
        window.fitzToast('Added photo URL', 'success');
        renderInspector();
      } catch (err) {
        window.fitzToast(err.message, 'error');
      }
    });
    galSection.append(urlForm);
    root.append(galSection);
  }

  /* ---------- Add Product Cutout Studio ---------- */

  function readFileAsDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(new Error('Could not read file'));
      reader.readAsDataURL(file);
    });
  }

  async function processCreateImage() {
    if (!state.rawImage) {
      renderStudioPreview();
      return;
    }
    const enabled = $('#bg-remove-toggle').checked;
    const tolerance = Number($('#bg-tol-slider').value) || 40;
    $('#bg-tol-val').textContent = String(tolerance);

    if (!enabled) {
      state.processedImage = state.rawImage;
      state.cutoutConfidence = null;
      $('#cutout-meta').textContent = 'Background removal disabled — publishing original photo.';
      renderStudioPreview();
      return;
    }

    $('#cutout-meta').textContent = 'Running server garment segmentation (OpenCV GrabCut)…';
    try {
      const res = await api('/api/seller/preview-cutout', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ image: state.rawImage, tolerance }),
      });
      state.processedImage = res.image;
      state.cutoutConfidence = res.confidence;
      if (res.cleaned) {
        $('#cutout-meta').textContent = `Cutout ready (${res.processor} · ${res.confidence.toUpperCase()} confidence · ${res.width}×${res.height}px PNG).`;
      } else {
        $('#cutout-meta').textContent = 'Could not cleanly separate backdrop — review Original tab or adjust Edge Tolerance.';
      }
    } catch (_) {
      try {
        const res = await window.FitzBgRemove.processDataUrl(state.rawImage, { enabled: true, tolerance });
        state.processedImage = res.dataUrl;
        $('#cutout-meta').textContent = res.cleaned
          ? `Browser fallback cutout (${Math.round(res.removedRatio * 100)}% removed · ${res.width}×${res.height}px).`
          : 'Complex backdrop detected — keeping original unless tolerance is raised.';
      } catch (err) {
        state.processedImage = state.rawImage;
        $('#cutout-meta').textContent = err.message;
      }
    }
    renderStudioPreview();
  }

  function createMiniArticulatedMannequin(armAngle = 0) {
    const svgNS = 'http://www.w3.org/2000/svg';
    const wrap = document.createElement('div');
    wrap.innerHTML = `
      <svg class="mannequin-base" viewBox="0 0 360 620" role="img" aria-label="Mannequin preview">
        <defs>
          <linearGradient id="mBody" x1="15%" y1="0%" x2="88%" y2="100%">
            <stop offset="0%" stop-color="#3c3c44"/><stop offset="68%" stop-color="#1b1b20"/><stop offset="100%" stop-color="#111115"/>
          </linearGradient>
          <linearGradient id="mLimb" x1="0%" y1="0%" x2="100%" y2="0%">
            <stop offset="0%" stop-color="#34343c"/><stop offset="48%" stop-color="#222228"/><stop offset="100%" stop-color="#141418"/>
          </linearGradient>
        </defs>
        <rect width="360" height="620" fill="#0d0d10"/>
        <g stroke="rgba(255,255,255,0.28)" stroke-width="1.25" stroke-linejoin="round" stroke-linecap="round">
          <path d="M166 101 C166 112 164 119 156 124 L204 124 C196 119 194 112 194 101 Z" fill="url(#mBody)"/>
          <path d="M180 34 C199 34 211 49 210 69 C209 86 198 104 180 105 C162 104 151 86 150 69 C149 49 161 34 180 34 Z" fill="url(#mBody)"/>
          <g class="mannequin-arm mannequin-arm-left" style="transform: rotate(${armAngle}deg)">
            <circle cx="124" cy="144" r="11" fill="url(#mLimb)" stroke="none"/>
            <path d="M126 136 C115 141 110 156 107 180 L102 246 C100 268 100 294 99 314 C98 325 101 338 107 342 C112 344 117 339 118 329 L121 274 C122 244 126 206 131 184 Z" fill="url(#mLimb)"/>
          </g>
          <g class="mannequin-arm mannequin-arm-right" style="transform: rotate(${-armAngle}deg)">
            <circle cx="236" cy="144" r="11" fill="url(#mLimb)" stroke="none"/>
            <path d="M234 136 C245 141 250 156 253 180 L258 246 C260 268 260 294 261 314 C262 325 259 338 253 342 C248 344 243 339 242 329 L239 274 C238 244 234 206 229 184 Z" fill="url(#mLimb)"/>
          </g>
          <path d="M135 312 C133 346 136 392 142 442 C145 474 145 516 146 552 L144 567 C138 573 130 578 130 582 C130 585 144 586 156 586 C164 586 168 582 169 576 L171 552 C173 514 176 472 175 442 C174 404 177 368 179 342 L180 326 Z" fill="url(#mLimb)"/>
          <path d="M225 312 C227 346 224 392 218 442 C215 474 215 516 214 552 L216 567 C222 573 230 578 230 582 C230 585 216 586 204 586 C196 586 192 582 191 576 L189 552 C187 514 184 472 185 442 C186 404 183 368 181 342 L180 326 Z" fill="url(#mLimb)"/>
          <path d="M156 123 C142 128 131 131 124 137 C121 154 125 174 131 196 C137 220 140 250 137 278 C134 295 133 308 136 320 C145 334 164 342 180 342 C196 342 215 334 224 320 C227 308 226 295 223 278 C220 250 223 220 229 196 C235 174 239 154 236 137 C229 131 218 128 204 123 C196 128 188 131 180 131 C172 131 164 128 156 123 Z" fill="url(#mBody)"/>
        </g>
      </svg>`;
    return wrap.firstElementChild;
  }

  async function renderStudioPreview() {
    const box = $('#studio-preview-box');
    box.replaceChildren();
    if (!state.rawImage) {
      box.append(el('span', 'muted', 'No image uploaded yet'));
      return;
    }
    if (state.previewMode === 'mannequin') {
      const wrap = el('div', 'studio-mini-mannequin');
      const cat = ($('#create-category-input').value || 'Top').trim();
      const name = ($('#create-form [name="item_name"]')?.value || '').trim();
      const enabled = $('#bg-remove-toggle').checked;
      const tolerance = Number($('#bg-tol-slider').value) || 40;
      const cacheKey = `${cat}|${enabled}|${tolerance}|${(state.processedImage || state.rawImage).slice(-40)}`;

      if (state.fittedPreviewKey === cacheKey && state.fittedPreviewImage) {
        const base = createMiniArticulatedMannequin(state.fittedPreviewArmAngle || 0);
        const overlay = el('img', 'garment-overlay fitted-layer');
        overlay.src = state.fittedPreviewImage;
        overlay.alt = 'Garment anatomically fitted on mannequin';
        wrap.append(base, overlay);
        box.append(wrap);
        return;
      }

      const base = createMiniArticulatedMannequin(0);
      const overlay = el('img', 'garment-overlay');
      // Show immediate cutout while server fits garment onto mannequin
      const lowCat = cat.toLowerCase();
      if (lowCat === 'outerwear') overlay.classList.add('outerwear-garment');
      if (lowCat === 'bottom') overlay.classList.add('bottom-garment');
      if (lowCat === 'footwear') overlay.classList.add('footwear-garment');
      if (lowCat === 'dress') overlay.classList.add('dress-garment');
      if (lowCat === 'accessory') overlay.classList.add('accessory-garment');
      overlay.src = state.processedImage || state.rawImage;
      overlay.alt = 'Garment cutout on mannequin';
      wrap.append(base, overlay);
      box.append(wrap);

      try {
        const res = await api('/api/seller/preview-fitted', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            image: state.processedImage || state.rawImage,
            category: cat,
            item_name: name,
            body_size: 'M',
            remove_bg: false,
            tolerance,
          }),
        });
        if (state.previewMode === 'mannequin' && overlay.isConnected) {
          const deg = Number(res.arm_angle || 0);
          state.fittedPreviewKey = cacheKey;
          state.fittedPreviewImage = res.image;
          state.fittedPreviewArmAngle = deg;
          const leftArm = base.querySelector('.mannequin-arm-left');
          const rightArm = base.querySelector('.mannequin-arm-right');
          if (leftArm) leftArm.style.transform = `rotate(${deg}deg)`;
          if (rightArm) rightArm.style.transform = `rotate(${-deg}deg)`;
          overlay.className = 'garment-overlay fitted-layer';
          overlay.src = res.image;
        }
      } catch (_) {}
      return;
    }
    const img = el('img', 'cutout-img');
    img.src = state.previewMode === 'original' ? state.rawImage : (state.processedImage || state.rawImage);
    img.alt = 'Uploaded garment preview';
    box.append(img);
  }

  async function handlePickedCreateFile(file) {
    if (!file) return;
    if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) {
      return window.fitzToast('Use a PNG, JPEG, or WebP file', 'error');
    }
    if (file.size > 5 * 1024 * 1024) {
      return window.fitzToast('Image must be under 5 MB', 'error');
    }
    state.rawImage = await readFileAsDataUrl(file);
    await processCreateImage();
  }

  /* ---------- Orders Tab ---------- */

  function renderOrders() {
    const wrap = $('#seller-orders-wrap');
    wrap.replaceChildren();
    if (!state.orders.length) {
      wrap.append(el('p', 'empty', 'No purchases yet. Complete a simulated checkout from the Shop or Try-On page to see orders appear here in real time.'));
      return;
    }
    const tableWrap = el('div', 'table-wrap');
    const table = el('table', 'data-table');
    table.innerHTML = `
      <thead>
        <tr>
          <th>Order</th>
          <th>Garment</th>
          <th>Size / Qty</th>
          <th>Buyer</th>
          <th>Total</th>
          <th>Status</th>
        </tr>
      </thead>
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

      const sizeTd = el('td', '', `${ord.size} × ${ord.quantity}`);
      const buyerTd = el('td');
      buyerTd.append(el('strong', '', ord.buyer_name), el('br'), el('small', 'muted', ord.buyer_email));

      const totalTd = el('td', '', money(ord.total_price));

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
            const res = await api('/api/seller/orders/' + encodeURIComponent(ord.id), {
              method: 'PATCH',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ status: sel.value }),
            });
            ord.status = res.order.status;
            window.fitzToast(`Order ${ord.order_code} → ${ord.status.toUpperCase()}`, 'success');
            if (ord.status === 'cancelled') await loadCatalog();
            renderOrders();
          } catch (err) {
            window.fitzToast(err.message, 'error');
            sel.value = ord.status;
          }
        });
        statusTd.append(sel);
      }

      tr.append(codeTd, itemTd, sizeTd, buyerTd, totalTd, statusTd);
      tbody.append(tr);
    }
    tableWrap.append(table);
    wrap.append(tableWrap);
  }

  /* ---------- Analytics Tab ---------- */

  function renderAnalytics() {
    const kpiGrid = $('#seller-kpi-grid');
    kpiGrid.replaceChildren();
    const s = state.analyticsSummary || {
      tryons: 0, saves: 0, purchase_clicks: 0, orders_count: 0, revenue: 0, products_live: 0, products_total: 0,
    };
    const kpis = [
      ['TOTAL TRY-ONS', String(s.tryons), `${s.saves} wardrobe saves`],
      ['STORE BUY CLICKS', String(s.purchase_clicks), 'External redirects tracked'],
      ['COMPLETED ORDERS', String(s.orders_count), `${s.units_sold || 0} units purchased`],
      ['GROSS REVENUE', money(s.revenue), `${s.products_live}/${s.products_total} items live`],
    ];
    for (const [label, val, sub] of kpis) {
      const card = el('div', 'kpi-card');
      card.append(el('span', 'kpi-label', label), el('strong', 'kpi-value', val), el('span', 'kpi-sub', sub));
      kpiGrid.append(card);
    }

    const wrap = $('#seller-analytics-wrap');
    wrap.replaceChildren();
    if (!state.items.length) {
      wrap.append(el('p', 'empty', 'Upload garments to start tracking try-on and purchase performance.'));
      return;
    }

    const sorted = [...state.items].sort((a, b) => {
      const av = (a.analytics || {})[state.sortKey] || 0;
      const bv = (b.analytics || {})[state.sortKey] || 0;
      return (av - bv) * state.sortDir;
    });

    const tableWrap = el('div', 'table-wrap');
    const table = el('table', 'data-table');
    const thead = el('thead');
    const hrow = el('tr');
    const cols = [
      ['item_name', 'Garment', false],
      ['tryons', 'Try-Ons', true],
      ['saves', 'Saves', true],
      ['purchase_clicks', 'Buy Clicks', true],
      ['purchases', 'Purchases', true],
      ['revenue', 'Revenue', true],
      ['visible', 'Status', false],
    ];
    for (const [key, label, sortable] of cols) {
      const th = el('th');
      if (sortable) {
        const btn = el('button', 'sort-btn', label + (state.sortKey === key ? (state.sortDir < 0 ? ' ↓' : ' ↑') : ''));
        btn.type = 'button';
        btn.addEventListener('click', () => {
          if (state.sortKey === key) state.sortDir *= -1;
          else { state.sortKey = key; state.sortDir = -1; }
          renderAnalytics();
        });
        th.append(btn);
      } else {
        th.textContent = label;
      }
      hrow.append(th);
    }
    thead.append(hrow);
    table.append(thead);

    const tbody = el('tbody');
    for (const item of sorted) {
      const st = item.analytics || { tryons: 0, saves: 0, purchase_clicks: 0, purchases: 0, revenue: 0 };
      const tr = el('tr');
      const itemTd = el('td');
      const cell = el('div', 'item-cell');
      const img = el('img');
      img.loading = 'lazy';
      img.onerror = () => { if (img.src !== item.image) img.src = item.image; };
      img.src = item.visible ? (item.cutout_url || item.image) : item.image;
      img.alt = '';
      cell.append(img, el('span', '', item.item_name));
      itemTd.append(cell);

      const statusTd = el('td');
      const badge = el('span', 'status-badge ' + (item.visible ? 'live' : 'draft'));
      badge.append(el('span', 'dot'), document.createTextNode(item.visible ? 'Live' : 'Draft'));
      statusTd.append(badge);

      tr.append(
        itemTd,
        el('td', '', st.tryons),
        el('td', '', st.saves),
        el('td', '', st.purchase_clicks),
        el('td', '', st.purchases),
        el('td', '', money(st.revenue)),
        statusTd,
      );
      tbody.append(tr);
    }
    table.append(tbody);
    tableWrap.append(table);
    wrap.append(tableWrap);
  }

  /* ---------- Event Wiring ---------- */

  document.querySelectorAll('.side-tab').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  });

  $('#hero-add-btn').addEventListener('click', () => switchTab('create'));
  $('#back-to-inv-btn').addEventListener('click', () => switchTab('inventory'));
  $('#refresh-orders-btn').addEventListener('click', loadOrders);
  $('#seller-filter').addEventListener('input', renderInventoryList);

  document.querySelectorAll('#inv-status-pills .filter-pill').forEach((pill) => {
    pill.addEventListener('click', () => {
      state.statusFilter = pill.dataset.status;
      document.querySelectorAll('#inv-status-pills .filter-pill').forEach((p) => p.classList.toggle('active', p === pill));
      renderInventoryList();
    });
  });

  // Dropzone & Cutout studio controls
  const dropzone = $('#create-dropzone');
  const fileInput = $('#create-file-input');
  fileInput.addEventListener('change', () => handlePickedCreateFile(fileInput.files[0]));
  dropzone.addEventListener('dragover', (e) => { e.preventDefault(); dropzone.classList.add('dragover'); });
  dropzone.addEventListener('dragleave', () => dropzone.classList.remove('dragover'));
  dropzone.addEventListener('drop', (e) => {
    e.preventDefault();
    dropzone.classList.remove('dragover');
    if (e.dataTransfer.files[0]) handlePickedCreateFile(e.dataTransfer.files[0]);
  });

  $('#bg-remove-toggle').addEventListener('change', processCreateImage);
  $('#bg-tol-slider').addEventListener('input', () => {
    $('#bg-tol-val').textContent = $('#bg-tol-slider').value;
    clearTimeout(state.previewTimer);
    state.previewTimer = setTimeout(processCreateImage, 220);
  });
  $('#create-category-input').addEventListener('change', renderStudioPreview);

  document.querySelectorAll('.preview-tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.previewMode = btn.dataset.preview;
      document.querySelectorAll('.preview-tab').forEach((b) => b.classList.toggle('active', b === btn));
      renderStudioPreview();
    });
  });

  $('#create-reset-btn').addEventListener('click', () => {
    $('#create-form').reset();
    if (state.user?.brand_name) $('#create-brand-input').value = state.user.brand_name;
    fileInput.value = '';
    $('#bg-tol-val').textContent = '38';
    state.rawImage = null;
    state.processedImage = null;
    state.fittedPreviewKey = null;
    state.fittedPreviewImage = null;
    state.fittedPreviewArmAngle = 0;
    $('#create-status').textContent = '';
    $('#create-success-banner').hidden = true;
    $('#cutout-meta').textContent = 'Upload a garment image to preview its transparent cutout and mannequin fit.';
    renderStudioPreview();
  });

  $('#create-form').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const statusNode = $('#create-status');
    const submitBtn = $('#create-submit-btn');
    statusNode.className = 'status';
    if (!state.processedImage && !state.rawImage) {
      statusNode.className = 'status error';
      statusNode.textContent = 'Upload a garment photo first.';
      return;
    }
    submitBtn.disabled = true;
    submitBtn.textContent = 'Uploading…';
    statusNode.textContent = 'Saving product to catalog…';

    try {
      const fd = new FormData(ev.currentTarget);
      const payload = {
        item_name: String(fd.get('item_name') || '').trim(),
        brand: String(fd.get('brand') || '').trim(),
        price: Number(fd.get('price')),
        category: String(fd.get('category') || 'Top'),
        color: String(fd.get('color') || '').trim(),
        description: String(fd.get('description') || '').trim(),
        store_url: String(fd.get('store_url') || '').trim(),
        sizes: {
          S: Number(fd.get('S')),
          M: Number(fd.get('M')),
          L: Number(fd.get('L')),
        },
        visible: fd.has('visible'),
        image: state.processedImage || state.rawImage,
      };
      const res = await api('/api/seller/items', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const created = res.item;
      state.selectedId = created.listing_id;
      await loadCatalog();
      window.fitzToast(`Uploaded "${created.item_name}"`, 'success');

      $('#create-success-title').textContent = `"${created.item_name}" saved`;
      $('#create-success-sub').textContent = created.visible
        ? 'Live now in the Shop and Try-On studio with S/M/L stock ready for checkout.'
        : 'Saved as a hidden draft. Publish it from Inventory whenever ready.';
      $('#create-tryon-link').href = '/tryon.html?item=' + encodeURIComponent(created.listing_id);
      $('#create-tryon-link').hidden = !created.visible;
      $('#create-success-banner').hidden = false;

      ev.currentTarget.reset();
      if (state.user?.brand_name) $('#create-brand-input').value = state.user.brand_name;
      fileInput.value = '';
      $('#bg-tol-val').textContent = '38';
      $('#cutout-meta').textContent = 'Upload a garment image to preview its transparent cutout and mannequin fit.';
      state.rawImage = null;
      state.processedImage = null;
      state.fittedPreviewKey = null;
      state.fittedPreviewImage = null;
      state.fittedPreviewArmAngle = 0;
      statusNode.textContent = '';
      renderStudioPreview();
    } catch (err) {
      statusNode.className = 'status error';
      statusNode.textContent = err.message;
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = 'Save & Publish Product →';
    }
  });

  /* ---------- Init ---------- */

  async function init() {
    const user = await window.FitzAuth.ready;
    state.user = user;
    if (!user || !['seller', 'admin'].includes(user.role)) {
      $('#seller-gate').hidden = false;
      if (user && user.role === 'shopper') {
        $('#gate-title').textContent = 'Shopper Account Detected';
        $('#gate-copy').textContent = `Signed in as ${user.email} (Shopper). Switch to a Brand Seller or Admin account to upload clothes and manage inventory.`;
      }
      return;
    }

    $('#seller-workspace').hidden = false;
    $('#hero-add-btn').hidden = false;
    $('#studio-brand-name').textContent = (
      user.role === 'admin' ? 'ALL BRANDS (ADMIN)' : (user.brand_name || 'SELLER BRAND')
    ).toUpperCase();
    $('#studio-user-email').textContent = user.email;
    if (user.brand_name) $('#create-brand-input').value = user.brand_name;

    const params = new URLSearchParams(location.search);
    if (params.get('item')) state.selectedId = params.get('item');

    await Promise.all([loadCatalog(), loadOrders()]);

    const initialTab = params.get('tab');
    if (initialTab && ['inventory', 'create', 'orders', 'analytics'].includes(initialTab)) {
      switchTab(initialTab);
    }
  }

  init().catch((err) => window.fitzToast(err.message, 'error'));
})();
