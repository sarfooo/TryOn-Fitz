/**
 * TryOn Fitz — Shop & AI Lookbook controller (Issued Error edition).
 */
const $ = (selector) => document.querySelector(selector);
const state = {
  items: [],
  selected: [],
  avatar: null,
  imageModel: { enabled: false, model: 'Gemini', max_garments: 4 },
  detail: null,
  detailIndex: 0,
  detailSize: 'M',
  category: 'all',
  query: '',
  sort: 'featured',
  fetchAbort: null,
  searchTimer: null,
};

function money(value) {
  return '$' + Number(value || 0).toFixed(2);
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function effectiveSizes(item) {
  if (item && item.sizes && typeof item.sizes === 'object') return item.sizes;
  return { S: 1, M: 1, L: 1 };
}

function availableSizesText(item) {
  const sizes = effectiveSizes(item);
  const avail = ['S', 'M', 'L'].filter((s) => sizes[s] > 0);
  if (!avail.length) return 'Sold out';
  return avail.join(' / ');
}

function attachImgFallback(img, item) {
  img.src = item.cutout_url || item.image;
  img.onerror = () => {
    if (img.dataset.fallbackApplied) return;
    img.dataset.fallbackApplied = '1';
    img.src = item.image;
  };
}

async function api(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw Error(data.error || 'Request failed');
  return data;
}

function trackEvent(listing_id, event_type, size = null) {
  fetch('/api/events', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ listing_id, event_type, size }),
  }).catch(() => {});
}

function selected(item) {
  return state.selected.some((row) => row.listing_id === item.listing_id);
}

function toggleAiItem(item) {
  if (selected(item)) {
    state.selected = state.selected.filter((row) => row.listing_id !== item.listing_id);
    renderSelection();
    updateDetailButton();
    return 'removed';
  }
  if (state.selected.length >= state.imageModel.max_garments) {
    if (window.fitzToast) window.fitzToast(`Max ${state.imageModel.max_garments} garments in one AI Look. Remove a piece first.`, 'error');
    return 'full';
  }
  state.selected.push(item);
  renderSelection();
  updateDetailButton();
  return 'added';
}

function renderItems() {
  const grid = $('#items');
  grid.replaceChildren();
  $('#item-count').textContent = state.items.length + (state.items.length === 1 ? ' PIECE' : ' PIECES');

  if (!state.items.length) {
    const emptyWrap = el('div', 'empty');
    emptyWrap.style.gridColumn = '1 / -1';
    emptyWrap.append(el('p', '', 'No published garments match your current filter.'));
    if (state.category !== 'all' || state.query || state.sort !== 'featured') {
      const resetBtn = el('button', 'btn-outline btn-sm', 'Reset Filters');
      resetBtn.type = 'button';
      resetBtn.style.marginTop = '12px';
      resetBtn.addEventListener('click', () => {
        state.category = 'all';
        state.query = '';
        state.sort = 'featured';
        const searchEl = $('#shop-search');
        const sortEl = $('#shop-sort');
        if (searchEl) searchEl.value = '';
        if (sortEl) sortEl.value = 'featured';
        document.querySelectorAll('.filter-pill[data-cat]').forEach((b) => {
          b.classList.toggle('active', b.dataset.cat === 'all');
        });
        fetchCatalog();
      });
      emptyWrap.append(resetBtn);
    }
    grid.append(emptyWrap);
    return;
  }

  for (const item of state.items) {
    const card = el('article', 'item');
    const open = el('button', 'item-open');
    open.type = 'button';
    open.setAttribute('aria-label', 'Inspect ' + item.item_name);

    const image = el('img');
    attachImgFallback(image, item);
    image.alt = item.item_name;
    image.loading = 'lazy';
    open.append(image);

    open.append(el('span', 'item-badge', item.brand || 'ISSUED ERROR'));
    open.addEventListener('click', () => showDetail(item));

    const body = el('div', 'item-body');
    const meta = el('div', 'item-meta');
    meta.append(el('span', '', item.category || 'Apparel'), el('strong', '', money(item.price)));

    const title = el('button', 'item-title', item.item_name);
    title.type = 'button';
    title.addEventListener('click', () => showDetail(item));

    const foot = el('div', 'item-foot');
    const sizeText = availableSizesText(item);
    foot.append(el('span', '', sizeText === 'Sold out' ? 'Sold out' : 'Sizes: ' + sizeText));

    const footActions = el('div', 'item-foot-actions');
    const tryOn = el('a', 'mini-button', 'Try On →');
    tryOn.href = '/tryon.html?item=' + encodeURIComponent(item.listing_id);
    footActions.append(tryOn);
    foot.append(footActions);

    body.append(meta, title, foot);
    card.append(open, body);
    grid.append(card);
  }
}

function renderSelection() {
  $('#count').textContent = state.selected.length + ' / ' + state.imageModel.max_garments;
  const list = $('#selected');
  list.replaceChildren();
  if (!state.selected.length) {
    list.append(el('p', 'empty', 'Add garments from the collection to compose a full look.'));
  }
  for (const item of state.selected) {
    const row = el('div', 'selected-item');
    const image = el('img');
    attachImgFallback(image, item);
    image.alt = '';
    const name = el('span', '', item.item_name);
    const remove = el('button', '', '×');
    remove.type = 'button';
    remove.setAttribute('aria-label', 'Remove ' + item.item_name);
    remove.addEventListener('click', () => {
      state.selected = state.selected.filter((piece) => piece.listing_id !== item.listing_id);
      renderSelection();
      updateDetailButton();
    });
    row.append(image, name, remove);
    list.append(row);
  }
  $('#render-btn').disabled = !state.imageModel.enabled || !state.avatar || !state.selected.length;
}

function updateDetailButton() {
  const item = state.detail;
  if (!item) return;
  const isSelected = selected(item);
  $('#detail-add').disabled = !isSelected && state.selected.length >= state.imageModel.max_garments;
  $('#detail-add').textContent = isSelected ? 'Remove from AI Look ×' : 'Add to AI Look +';
}

function showDetail(item) {
  state.detail = item;
  state.detailIndex = 0;
  trackEvent(item.listing_id, 'view');

  const catLabel = [item.brand || 'ISSUED ERROR', item.category, item.subcategory].filter(Boolean).join(' // ');
  $('#detail-category').textContent = catLabel;
  $('#detail-title').textContent = item.item_name;
  $('#detail-price').textContent = money(item.price);
  $('#detail-desc').textContent = item.description || (item.color ? `Colorway: ${item.color}` : '');

  const sizes = effectiveSizes(item);
  const firstAvail = ['S', 'M', 'L'].find((s) => sizes[s] > 0) || null;
  state.detailSize = firstAvail || 'M';

  const sizeWrap = $('#detail-sizes');
  sizeWrap.replaceChildren();
  for (const size of ['S', 'M', 'L']) {
    const button = el('button', 'size-chip' + (size === state.detailSize && sizes[size] > 0 ? ' selected' : ''), size);
    button.type = 'button';
    button.disabled = !(sizes[size] > 0);
    button.title = button.disabled ? 'Sold out' : `${sizes[size]} in stock`;
    button.addEventListener('click', () => {
      state.detailSize = size;
      sizeWrap.querySelectorAll('button').forEach((b) => b.classList.remove('selected'));
      button.classList.add('selected');
      $('#detail-size').textContent = `${sizes[size]} left in size ${size}`;
      $('#detail-try').href = '/tryon.html?item=' + encodeURIComponent(item.listing_id) + '&size=' + size;
    });
    sizeWrap.append(button);
  }

  $('#detail-size').textContent = firstAvail ? `${sizes[firstAvail]} left in size ${firstAvail}` : 'Currently sold out across S/M/L';
  $('#detail-try').href = '/tryon.html?item=' + encodeURIComponent(item.listing_id) + (firstAvail ? '&size=' + firstAvail : '');
  $('#detail-purchase').disabled = !firstAvail;
  $('#detail-purchase').textContent = firstAvail ? `Purchase Now — ${money(item.price)}` : 'Sold Out';

  const buy = $('#detail-buy');
  buy.hidden = !item.store_url;
  if (item.store_url) buy.href = item.store_url;

  const source = $('#detail-source');
  source.href = item.product_url || '#';
  source.hidden = !item.product_url || (item.store_url && item.product_url === item.store_url);

  renderGallery();
  updateDetailButton();
  $('#item-dialog').showModal();
}

function renderGallery() {
  const rawImages = state.detail.images || [state.detail.image];
  const images = state.detail.cutout_url ? [state.detail.cutout_url, ...rawImages.slice(1)] : rawImages;
  const main = $('#detail-main');
  main.onerror = () => {
    if (main.src !== state.detail.image) main.src = state.detail.image;
  };
  main.src = images[state.detailIndex];
  main.alt = state.detail.item_name + ', photo ' + (state.detailIndex + 1);
  $('#detail-counter').textContent = 'Photo ' + (state.detailIndex + 1) + ' of ' + images.length;

  const thumbs = $('#detail-thumbs');
  thumbs.replaceChildren();
  images.forEach((url, index) => {
    const button = el('button', index === state.detailIndex ? 'active' : '');
    button.type = 'button';
    button.setAttribute('aria-label', 'Show photo ' + (index + 1));
    const image = el('img');
    image.src = url;
    image.alt = '';
    button.append(image);
    button.addEventListener('click', () => {
      state.detailIndex = index;
      renderGallery();
    });
    thumbs.append(button);
  });
}

async function fetchCatalog() {
  if (state.fetchAbort) state.fetchAbort.abort();
  state.fetchAbort = new AbortController();
  const statusEl = $('#catalog-status');
  statusEl.className = 'status';

  const params = new URLSearchParams();
  if (state.query) params.set('q', state.query);
  if (state.category !== 'all') params.set('category', state.category);
  if (state.sort !== 'featured') params.set('sort', state.sort);
  const qs = params.toString();

  try {
    const data = await api('/api/catalog' + (qs ? '?' + qs : ''), { signal: state.fetchAbort.signal });
    state.items = data.items || [];
    statusEl.textContent = state.items.length
      ? 'Click any piece to inspect sizing, try on, or purchase.'
      : 'No published pieces match this filter. Upload or publish items in Seller Studio.';
    renderItems();
  } catch (err) {
    if (err.name === 'AbortError') return;
    statusEl.className = 'status error';
    statusEl.textContent = 'Could not load catalog: ' + err.message + ' ';
    const retry = el('button', 'btn-outline btn-sm', 'Retry');
    retry.type = 'button';
    retry.addEventListener('click', () => fetchCatalog());
    statusEl.append(retry);
  }
}

$('#dialog-close').addEventListener('click', () => $('#item-dialog').close());
$('#item-dialog').addEventListener('click', (event) => {
  if (event.target === $('#item-dialog')) $('#item-dialog').close();
});
$('#detail-add').addEventListener('click', () => {
  const outcome = toggleAiItem(state.detail);
  if (outcome === 'added') window.fitzToast('Added to AI Photo Look', 'info');
  else if (outcome === 'removed') window.fitzToast('Removed from AI Photo Look', 'info');
});
$('#detail-buy').addEventListener('click', () => {
  if (state.detail) trackEvent(state.detail.listing_id, 'purchase_click', state.detailSize);
});
$('#detail-purchase').addEventListener('click', () => {
  if (!state.detail) return;
  const target = state.detail;
  $('#item-dialog').close();
  window.FitzCheckout.open(target, {
    size: state.detailSize,
    onSuccess: (_order, updatedItem) => {
      Object.assign(target, updatedItem);
      renderItems();
    },
  });
});
$('#detail-save').addEventListener('click', async () => {
  if (!state.detail) return;
  const user = (await window.FitzAuth.ready) || window.FitzAuth?.user;
  if (!user) {
    location.href = '/account.html?next=' + encodeURIComponent(location.pathname);
    return;
  }
  try {
    await api('/api/me/wardrobe', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ listing_id: state.detail.listing_id, size: state.detailSize }),
    });
    window.fitzToast('Saved to My Wardrobe', 'success');
  } catch (err) {
    window.fitzToast(err.message, 'error');
  }
});

$('#shop-search').addEventListener('input', () => {
  state.query = $('#shop-search').value.trim();
  clearTimeout(state.searchTimer);
  state.searchTimer = setTimeout(() => fetchCatalog(), 180);
});
$('#shop-sort').addEventListener('change', () => {
  state.sort = $('#shop-sort').value;
  fetchCatalog();
});
document.querySelectorAll('#category-pills .filter-pill').forEach((pill) => {
  pill.addEventListener('click', () => {
    state.category = pill.dataset.cat;
    document.querySelectorAll('#category-pills .filter-pill').forEach((p) => p.classList.toggle('active', p === pill));
    fetchCatalog();
  });
});

$('#avatar-file').addEventListener('change', async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  if (file.size > 5 * 1024 * 1024) {
    $('#render-status').textContent = 'Model photo must be under 5 MB.';
    return;
  }
  state.avatar = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
  $('#avatar').src = state.avatar;
  $('#avatar').hidden = false;
  $('#stage-placeholder').hidden = true;
  $('#render-result').hidden = true;
  $('#stage-state').textContent = 'YOUR MODEL';
  $('#render-status').textContent = 'Photo ready. Select clothes to render with Gemini.';
  const clearBtn = $('#clear-avatar-btn');
  if (clearBtn) clearBtn.hidden = false;
  renderSelection();
  event.target.value = '';
});

const clearAvatarBtn = $('#clear-avatar-btn');
if (clearAvatarBtn) {
  clearAvatarBtn.addEventListener('click', () => {
    state.avatar = null;
    $('#avatar').hidden = true;
    $('#avatar').removeAttribute('src');
    $('#render-result').hidden = true;
    $('#stage-placeholder').hidden = false;
    $('#stage-state').textContent = 'READY';
    $('#render-status').textContent = state.imageModel.enabled
      ? 'Upload a model photo and select clothes to render.'
      : 'Gemini rendering requires GOOGLE_API_KEY on the server. Mannequin Try-On is ready now.';
    clearAvatarBtn.hidden = true;
    renderSelection();
  });
}

$('#render-btn').addEventListener('click', async () => {
  const user = (await window.FitzAuth.ready) || window.FitzAuth?.user;
  if (!user) {
    window.fitzToast('Log in first to generate AI outfit previews', 'error');
    location.href = '/account.html?next=/';
    return;
  }
  const button = $('#render-btn');
  button.disabled = true;
  button.textContent = 'Generating…';
  $('#render-status').textContent = 'Gemini is compositing your look…';
  try {
    const data = await api('/api/render', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ avatar: state.avatar, garments: state.selected.map((item) => item.image) }),
    });
    $('#result-img').src = data.image;
    $('#render-result').hidden = false;
    $('#stage-state').textContent = 'GEMINI PREVIEW';
    $('#render-status').textContent = 'Rendered in ' + (data.elapsed_ms / 1000).toFixed(1) + 's.';
  } catch (error) {
    $('#render-status').textContent = error.message;
  } finally {
    button.textContent = 'Generate Outfit Image ↗';
    renderSelection();
  }
});

Promise.all([fetchCatalog(), api('/api/config')]).then(([, config]) => {
  state.imageModel = config.image_model;
  $('#render-status').textContent = state.imageModel.enabled
    ? 'Upload a model photo and select clothes to render.'
    : 'Gemini rendering requires GOOGLE_API_KEY on the server. Mannequin Try-On is ready now.';
  renderSelection();
}).catch((error) => {
  $('#catalog-status').textContent = 'Could not load the collection: ' + error.message;
});
