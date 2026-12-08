/**
 * TryOn Fitz — Articulated Anatomical Mannequin Try-On, Full-Fit Layering & Purchase controller.
 * Loads 1:1 mannequin-registered fitted PNGs (/api/fitted/<id>?body=S|M|L) and articulates the
 * mannequin's left/right arms smoothly via X-Fitz-Arm-Angle so arms thread straight through sleeve holes.
 */
const qs = (selector) => document.querySelector(selector);
const params = new URLSearchParams(location.search);
let currentItem = null;
let bodySize = 'M';
let bodyTouched = false;
let selectedSize = ['S', 'M', 'L'].includes(params.get('size')) ? params.get('size') : null;
let useFitted = true;
let timeoutId = null;
let attempt = 0;

// Sprint 03: mannequin body measurements (cm). S/M/L chips act as presets; custom values override them.
const SIZE_MEASUREMENTS = {
  S: { height: 160, chest: 88, waist: 72, hip: 92 },
  M: { height: 175, chest: 100, waist: 82, hip: 102 },
  L: { height: 185, chest: 110, waist: 92, hip: 112 },
};
let measurements = { ...SIZE_MEASUREMENTS.M };
let customMeasurements = false;

let primaryArmAngle = 0;
let primaryBlobUrl = null;
// Active complementary outfit layers keyed by slot: { item, blobUrl, armAngle }
const activeLayers = new Map();
let catalogItems = [];

// Pants drape naturally OVER sneaker collars; outerwear sits over tops & bottoms
const SLOT_Z = { footwear: 2, bottom: 3, top: 4, dress: 4, outerwear: 5, accessory: 6 };

function effectiveSizes(item) {
  if (item && item.sizes && typeof item.sizes === 'object') return item.sizes;
  return { S: 1, M: 1, L: 1 };
}

function resolveSlot(item) {
  const cat = String(item?.category || '').trim().toLowerCase();
  const name = String(item?.item_name || '').trim().toLowerCase();
  if (cat.startsWith('footwear')) return 'footwear';
  if (cat.startsWith('bottom')) return 'bottom';
  if (cat.startsWith('dress')) return 'dress';
  if (cat.startsWith('accessory')) return 'accessory';
  if (cat.startsWith('outerwear')) return 'outerwear';
  if (cat.startsWith('top')) return 'top';
  if (/\b(sneaker|sneakers|shoe|shoes|boot|boots|loafer|speedcat|ramones|jordan|trainer)\b/.test(name)) return 'footwear';
  if (/\b(jean|jeans|pant|pants|trouser|denim|shorts|cargo|sweatpants|skirt)\b/.test(name)) return 'bottom';
  if (/\b(dress|gown|jumpsuit)\b/.test(name)) return 'dress';
  if (/\b(bag|hat|cap|beanie|belt|scarf|sunglasses)\b/.test(name)) return 'accessory';
  if (/\b(jacket|coat|windbreaker|bomber|parka|hoodie|fleece)\b/.test(name)) return 'outerwear';
  return 'top';
}

function trackEvent(listing_id, event_type, size = null) {
  fetch('/api/events', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ listing_id, event_type, size }),
  }).catch(() => {});
}

function fittedUrlFor(item, size, armOverride) {
  const base = item.fitted_url || `/api/fitted/${encodeURIComponent(item.listing_id)}`;
  const sep = base.includes('?') ? '&' : '?';
  const m = new URLSearchParams({ body: size || bodySize });
  for (const key of ['height', 'chest', 'waist', 'hip']) {
    if (measurements[key] != null && measurements[key] !== '') m.set(key, String(measurements[key]));
  }
  if (armOverride != null) m.set('arm', String(armOverride));
  return `${base}${sep}${m.toString()}`;
}

// A top layered UNDER outerwear must be warped with straight arms (arm=0) so its
// sleeves don't poke out at an angle while the jacket holds the arms at 0 deg.
function layerArmOverride(item) {
  const outerwearActive = resolveSlot(currentItem) === 'outerwear' || activeLayers.has('outerwear');
  if (outerwearActive && resolveSlot(item) === 'top') return 0;
  return null;
}

function updateMeasureReadout() {
  const h = measurements.height ?? SIZE_MEASUREMENTS[bodySize].height;
  const c = measurements.chest ?? SIZE_MEASUREMENTS[bodySize].chest;
  const w = measurements.waist ?? SIZE_MEASUREMENTS[bodySize].waist;
  const p = measurements.hip ?? SIZE_MEASUREMENTS[bodySize].hip;
  const heightEl = qs('#mv-height');
  if (heightEl) heightEl.textContent = `${h}cm`;
  const chestEl = qs('#mv-chest');
  if (chestEl) chestEl.textContent = `${c}cm`;
  const waistEl = qs('#mv-waist');
  if (waistEl) waistEl.textContent = `${w}cm`;
  const hipEl = qs('#mv-hip');
  if (hipEl) hipEl.textContent = `${p}cm`;
  const readout = qs('#measure-readout');
  if (readout) {
    readout.textContent = `Mannequin ${bodySize} · ${h} cm tall · chest ${c} · waist ${w} · hip ${p}${customMeasurements ? ' (custom)' : ''}`;
  }
  applyMannequinShape();
}

// Dynamically resize the SVG mannequin from body measurements — mirrors fitting._map_dst:
// whole figure scales vertically with height (feet planted), upper body width with chest,
// legs width with hip. The fitted garment PNG is warped with the same factors server-side.
function fitFactors() {
  const m = measurements || SIZE_MEASUREMENTS[bodySize];
  const f = (key, base, lo, hi) => {
    const v = parseFloat(m[key]);
    if (!Number.isFinite(v) || v <= 0) return 1;
    return Math.max(lo, Math.min(hi, v / base));
  };
  return { height: f('height', 175, 0.95, 1.06), chest: f('chest', 100, 0.86, 1.18), hip: f('hip', 102, 0.88, 1.16) };
}

function applyMannequinShape() {
  const f = fitFactors();
  const svg = qs('.mannequin-base');
  const body = qs('#mq-body');
  if (body) {
    if (svg) svg.style.transform = 'none';
    body.style.transformBox = 'view-box';
    body.style.transformOrigin = '180px 620px';
    body.style.transition = 'transform 0.35s ease';
    body.style.transform = `scale(1, ${f.height})`;
  } else if (svg) {
    svg.style.transformOrigin = '50% 100%';
    svg.style.transform = `scale(1, ${f.height})`;
  }
  const up = qs('#mq-upper');
  if (up) {
    up.style.transformOrigin = '180px 0';
    up.style.transform = `scale(${f.chest}, 1)`;
  }
  const legs = qs('#mq-legs');
  if (legs) {
    legs.style.transformOrigin = '180px 0';
    legs.style.transform = `scale(${f.hip}, 1)`;
  }
}

function fillMeasureInputs() {
  const preset = SIZE_MEASUREMENTS[bodySize];
  const set = (id, key) => {
    const input = qs(id);
    if (input) input.value = measurements[key] ?? preset[key] ?? '';
  };
  set('#mv-height-in', 'height');
  set('#mv-chest-in', 'chest');
  set('#mv-waist-in', 'waist');
  set('#mv-hip-in', 'hip');
  updateMeasureReadout();
}

function readMeasureInputs() {
  const preset = SIZE_MEASUREMENTS[bodySize];
  const out = {};
  let anyCustom = false;
  const read = (id, key) => {
    const input = qs(id);
    const raw = input ? input.value.trim() : '';
    if (raw === '') return preset[key];
    const num = Number(raw);
    if (!Number.isFinite(num)) return preset[key];
    if (num !== preset[key]) anyCustom = true;
    return Math.round(num * 10) / 10;
  };
  out.height = read('#mv-height-in', 'height');
  out.chest = read('#mv-chest-in', 'chest');
  out.waist = read('#mv-waist-in', 'waist');
  out.hip = read('#mv-hip-in', 'hip');
  return { measurements: out, anyCustom };
}

async function saveMannequinProfile(extraNote) {
  if (!window.FitzAuth?.user) return;
  try {
    const response = await fetch('/api/me/mannequin', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ size: bodySize, measurements }),
    });
    const data = await response.json();
    if (response.ok) {
      window.FitzAuth.user = data.user;
      qs('#save-note').textContent = extraNote || 'Saved to your account.';
    }
  } catch (_) {}
}

async function fetchFittedAsset(item, size, armOverride = null) {
  const res = await fetch(fittedUrlFor(item, size, armOverride));
  if (!res.ok) throw new Error('Could not build fitted garment preview');
  const armAngle = parseFloat(res.headers.get('X-Fitz-Arm-Angle') || '0') || 0;
  const blob = await res.blob();
  const blobUrl = URL.createObjectURL(blob);
  return { blobUrl, armAngle };
}

function updateMannequinArmPose() {
  const leftArm = qs('#mannequin-left-arm');
  const rightArm = qs('#mannequin-right-arm');
  if (!leftArm || !rightArm) return;

  let deg = 0;
  if (useFitted && currentItem) {
    const primarySlot = resolveSlot(currentItem);
    // Outerwear takes priority (relaxed 0 deg sleeves), else active short-sleeve top drives arm angle
    if (primarySlot === 'outerwear' || activeLayers.has('outerwear')) {
      deg = primarySlot === 'outerwear' ? primaryArmAngle : (activeLayers.get('outerwear')?.armAngle || 0);
    } else if (primarySlot === 'top') {
      deg = primaryArmAngle;
    } else if (activeLayers.has('top')) {
      deg = activeLayers.get('top')?.armAngle || 0;
    }
  }
  leftArm.style.transform = `rotate(${deg}deg)`;
  rightArm.style.transform = `rotate(${-deg}deg)`;
}

function applyDrapeTransform() {
  const overlay = qs('#garment-overlay');
  const yOffset = Number(qs('#pos-y').value) || 0;
  const scalePct = Number(qs('#scale-g').value) || 100;
  qs('#pos-y-val').textContent = (yOffset > 0 ? '+' : '') + yOffset + '%';
  qs('#scale-val').textContent = scalePct + '%';
  if (useFitted) {
    overlay.style.transform = `translateY(${yOffset * 0.45}%) scale(${scalePct / 100})`;
  } else {
    const bodyScaleX = bodySize === 'S' ? 0.90 : bodySize === 'L' ? 1.09 : 1;
    overlay.style.transform = `translateY(${yOffset}%) scale(${(scalePct / 100) * bodyScaleX}, ${scalePct / 100})`;
  }
}

function renderBodyOptions() {
  const root = qs('#body-options');
  root.replaceChildren();
  for (const size of ['S', 'M', 'L']) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'size-chip' + (size === bodySize ? ' selected' : '');
    button.textContent = size;
    button.setAttribute('aria-pressed', String(size === bodySize));
    button.addEventListener('click', async () => {
      bodyTouched = true;
      bodySize = size;
      customMeasurements = false;
      measurements = { ...SIZE_MEASUREMENTS[size] };
      fillMeasureInputs();
      renderBodyOptions();
      qs('#mannequin-stage').dataset.size = size;
      updateMeasureReadout();
      if (useFitted && currentItem) {
        preview(true, true);
        reloadExtraLayers();
      } else {
        applyDrapeTransform();
      }
      await saveMannequinProfile('Saved to your account.');
    });
    root.append(button);
  }
}

function renderSizes() {
  const root = qs('#item-sizes');
  root.replaceChildren();
  const sizes = effectiveSizes(currentItem);
  if (!selectedSize || !sizes[selectedSize]) {
    selectedSize = ['S', 'M', 'L'].find((size) => sizes[size] > 0) || null;
  }
  for (const size of ['S', 'M', 'L']) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'size-chip' + (size === selectedSize ? ' selected' : '');
    button.textContent = size;
    button.setAttribute('aria-pressed', String(size === selectedSize));
    button.disabled = !(sizes[size] > 0);
    button.title = button.disabled ? 'Sold out' : `${sizes[size]} in stock`;
    button.addEventListener('click', () => {
      selectedSize = size;
      renderSizes();
    });
    root.append(button);
  }

  const purchaseBtn = qs('#purchase-btn');
  if (selectedSize) {
    qs('#stock-note').textContent = `Size ${selectedSize} selected · ${sizes[selectedSize]} in stock`;
    purchaseBtn.disabled = false;
    purchaseBtn.textContent = `Purchase Size ${selectedSize} — $${Number(currentItem.price || 0).toFixed(2)}`;
  } else {
    qs('#stock-note').textContent = 'All sizes are currently sold out.';
    purchaseBtn.disabled = true;
    purchaseBtn.textContent = 'Sold Out';
  }
  qs('#buy-link').hidden = !currentItem.store_url || !selectedSize;
}

function applyCategoryClass(overlay) {
  overlay.classList.remove(
    'fitted-layer',
    'top-garment',
    'outerwear-garment',
    'bottom-garment',
    'footwear-garment',
    'dress-garment',
    'accessory-garment',
  );
  const slot = resolveSlot(currentItem);
  overlay.classList.add(`${slot}-garment`);
  if (useFitted) {
    overlay.classList.add('fitted-layer');
  }
}

async function preview(allowFallback = true, keepVisibleWhileLoading = false) {
  if (!currentItem) return;
  const thisAttempt = ++attempt;
  const overlay = qs('#garment-overlay');
  clearTimeout(timeoutId);
  if (!keepVisibleWhileLoading) overlay.hidden = true;
  qs('#retry-btn').hidden = true;
  const slot = resolveSlot(currentItem);
  qs('#tryon-status').textContent = useFitted
    ? `Fitting ${slot === 'footwear' ? 'left & right shoes' : 'garment'} to ${bodySize} mannequin…`
    : 'Loading original photo…';

  applyCategoryClass(overlay);

  timeoutId = setTimeout(() => {
    if (thisAttempt === attempt) {
      attempt++;
      fail('Preview took too long. Retry or switch to original photo.');
    }
  }, 15000);

  try {
    let imgSrc = currentItem.image;
    if (useFitted) {
      // A top worn UNDER an outerwear layer must be re-fitted with straight arms (arm=0)
      const { blobUrl, armAngle } = await fetchFittedAsset(currentItem, bodySize, layerArmOverride(currentItem));
      if (thisAttempt !== attempt) {
        URL.revokeObjectURL(blobUrl);
        return;
      }
      if (primaryBlobUrl) URL.revokeObjectURL(primaryBlobUrl);
      primaryBlobUrl = blobUrl;
      primaryArmAngle = armAngle;
      imgSrc = blobUrl;
    }

    const load = new Image();
    load.onload = () => {
      if (thisAttempt !== attempt) return;
      clearTimeout(timeoutId);
      overlay.src = imgSrc;
      overlay.hidden = false;
      applyDrapeTransform();
      updateMannequinArmPose();
      qs('#tryon-status').textContent = useFitted
        ? (slot === 'footwear'
          ? `Left & right shoes fitted on ${bodySize} mannequin · Visual styling preview.`
          : `Tailored to ${bodySize} mannequin · Visual styling preview.`)
        : 'Original photo · Visual styling preview (actual fit may differ).';
      const toggleBtn = qs('#toggle-cutout-btn');
      toggleBtn.hidden = false;
      toggleBtn.textContent = useFitted ? 'View Original Photo' : 'Fit on Mannequin';
    };
    load.onerror = () => {
      if (thisAttempt !== attempt) return;
      clearTimeout(timeoutId);
      if (useFitted && allowFallback) {
        useFitted = false;
        preview(false, false);
        return;
      }
      fail('Could not load the garment image.');
    };
    load.src = imgSrc;
  } catch (_) {
    if (thisAttempt !== attempt) return;
    clearTimeout(timeoutId);
    if (useFitted && allowFallback) {
      useFitted = false;
      preview(false, false);
      return;
    }
    fail('Could not load the garment image.');
  }
}

function fail(message) {
  qs('#garment-overlay').hidden = true;
  qs('#tryon-status').textContent = message;
  qs('#retry-btn').hidden = false;
}

/* ---------- Full-Fit Complementary Layering ---------- */

function updateLookTotal() {
  const totalEl = qs('#fit-look-total');
  if (!totalEl) return;
  if (!currentItem || activeLayers.size === 0) {
    totalEl.hidden = true;
    return;
  }
  let sum = Number(currentItem.price || 0);
  for (const entry of activeLayers.values()) {
    sum += Number(entry.item?.price || 0);
  }
  const count = 1 + activeLayers.size;
  totalEl.textContent = `Full Look · ${count} pieces · $${sum.toFixed(2)}`;
  totalEl.hidden = false;
}

function renderExtraLayersOnStage() {
  const host = qs('#mannequin-extra-layers');
  host.replaceChildren();
  if (!useFitted) {
    updateMannequinArmPose();
    updateLookTotal();
    return;
  }
  for (const [slot, entry] of activeLayers.entries()) {
    if (!entry.blobUrl) continue;
    const img = document.createElement('img');
    img.className = 'extra-fit-layer';
    img.style.zIndex = String(SLOT_Z[slot] || 2);
    img.alt = `${entry.item.item_name} layered on mannequin`;
    img.src = entry.blobUrl;
    host.append(img);
  }
  qs('#clear-layers-btn').hidden = activeLayers.size === 0;
  updateLookTotal();
  updateMannequinArmPose();
}

async function reloadExtraLayers() {
  const entries = [...activeLayers.entries()];
  await Promise.all(
    entries.map(async ([slot, entry]) => {
      try {
        const { blobUrl, armAngle } = await fetchFittedAsset(entry.item, bodySize, layerArmOverride(entry.item));
        if (activeLayers.get(slot)?.item?.listing_id === entry.item.listing_id) {
          if (entry.blobUrl) URL.revokeObjectURL(entry.blobUrl);
          activeLayers.set(slot, { item: entry.item, blobUrl, armAngle });
        } else {
          URL.revokeObjectURL(blobUrl);
        }
      } catch (_) {}
    }),
  );
  renderExtraLayersOnStage();
}

function renderComplementaryControls() {
  if (!currentItem || !catalogItems.length) return;
  const primarySlot = resolveSlot(currentItem);
  const picks = [];
  const wantedSlots = ['outerwear', 'top', 'bottom', 'footwear'].filter((s) => s !== primarySlot);
  for (const slot of wantedSlots) {
    // top + outerwear may layer together (tee under a jacket) — z-order paints outerwear above top
    const candidates = catalogItems.filter((i) => i.listing_id !== currentItem.listing_id && resolveSlot(i) === slot);
    for (const candidate of candidates.slice(0, 3)) {
      picks.push({ slot, item: candidate });
    }
  }
  const panel = qs('#fit-layers-panel');
  const list = qs('#fit-layer-list');
  list.replaceChildren();
  if (!picks.length) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  for (const { slot, item } of picks) {
    const isActive = activeLayers.get(slot)?.item?.listing_id === item.listing_id;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'fit-layer-btn' + (isActive ? ' active' : '');
    btn.setAttribute('aria-pressed', String(isActive));
    const label = document.createElement('span');
    const norm = (s) => String(s || '').toLowerCase().replace(/[^a-z0-9]/g, '');
    const brandWords = String(item.brand || '').trim().split(/\s+/).map(norm).filter(Boolean);
    const normName = norm(item.item_name);
    const brandAlreadyInName =
      brandWords.length > 0 &&
      (normName.includes(norm(item.brand)) || (brandWords[0].length >= 3 && normName.startsWith(brandWords[0])));
    const title = item.brand && !brandAlreadyInName
      ? `${item.brand} ${item.item_name}`
      : item.item_name;
    label.textContent = (isActive ? '✓ ' : '+ ') + title;
    const tag = document.createElement('small');
    tag.textContent = slot.toUpperCase();
    btn.append(label, tag);
    btn.addEventListener('click', async () => {
      const existing = activeLayers.get(slot);
      if (existing?.item?.listing_id === item.listing_id) {
        if (existing.blobUrl) URL.revokeObjectURL(existing.blobUrl);
        activeLayers.delete(slot);
        renderComplementaryControls();
        renderExtraLayersOnStage();
        // Removing the outerwear layer returns any tee (primary or extra layer) to its natural arm angle
        if (slot === 'outerwear' && useFitted) {
          if (currentItem && resolveSlot(currentItem) === 'top') preview(true, true);
          if (activeLayers.has('top')) reloadExtraLayers();
        }
        return;
      }
      if (existing?.blobUrl) URL.revokeObjectURL(existing.blobUrl);
      activeLayers.set(slot, { item, blobUrl: null, armAngle: 0 });
      renderComplementaryControls();
      if (!useFitted) {
        useFitted = true;
        preview(true, false);
      }
      try {
        const { blobUrl, armAngle } = await fetchFittedAsset(item, bodySize, layerArmOverride(item));
        if (activeLayers.get(slot)?.item?.listing_id === item.listing_id) {
          activeLayers.set(slot, { item, blobUrl, armAngle });
          renderExtraLayersOnStage();
          // Adding outerwear over a tee: re-fit any active tee with straight arms so its
          // sleeves don't poke out of the jacket shoulders at the old angle
          if (slot === 'outerwear' && useFitted) {
            if (currentItem && resolveSlot(currentItem) === 'top') preview(true, true);
            if (activeLayers.has('top')) reloadExtraLayers();
          }
        } else {
          URL.revokeObjectURL(blobUrl);
        }
      } catch (_) {
        activeLayers.delete(slot);
        renderComplementaryControls();
        renderExtraLayersOnStage();
      }
    });
    list.append(btn);
  }
  qs('#clear-layers-btn').hidden = activeLayers.size === 0;
}

qs('#clear-layers-btn').addEventListener('click', () => {
  const hadOuterwear = activeLayers.has('outerwear');
  for (const entry of activeLayers.values()) {
    if (entry.blobUrl) URL.revokeObjectURL(entry.blobUrl);
  }
  activeLayers.clear();
  renderComplementaryControls();
  renderExtraLayersOnStage();
  if (hadOuterwear && useFitted && currentItem) preview(true, true);
});

qs('#retry-btn').addEventListener('click', () => preview(true, false));
qs('#toggle-cutout-btn').addEventListener('click', () => {
  useFitted = !useFitted;
  preview(false, false);
  renderExtraLayersOnStage();
});
qs('#pos-y').addEventListener('input', applyDrapeTransform);
qs('#scale-g').addEventListener('input', applyDrapeTransform);
qs('#reset-drape-btn').addEventListener('click', () => {
  qs('#pos-y').value = '0';
  qs('#scale-g').value = '100';
  applyDrapeTransform();
});

qs('#buy-link').addEventListener('click', () => {
  if (currentItem) trackEvent(currentItem.listing_id, 'purchase_click', selectedSize);
});

qs('#purchase-btn').addEventListener('click', () => {
  if (!currentItem || !selectedSize) return;
  window.FitzCheckout.open(currentItem, {
    size: selectedSize,
    onSuccess: (_order, updatedItem) => {
      Object.assign(currentItem, updatedItem);
      renderSizes();
    },
  });
});

qs('#save-wardrobe-btn').addEventListener('click', async () => {
  if (!currentItem) return;
  const user = (await window.FitzAuth.ready) || window.FitzAuth?.user;
  if (!user) {
    location.href = '/account.html?next=' + encodeURIComponent(location.pathname + location.search);
    return;
  }
  try {
    // Save the FULL outfit: the primary garment plus every active fit layer
    const outfit = [currentItem.listing_id, ...[...activeLayers.values()].map((entry) => entry.item.listing_id)];
    const res = await fetch('/api/me/wardrobe', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ listing_id: currentItem.listing_id, size: selectedSize || '', mannequin_size: bodySize, outfit }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Could not save');
    window.fitzToast(outfit.length > 1 ? `Saved full look (${outfit.length} pieces) to My Wardrobe` : 'Saved to My Wardrobe', 'success');
  } catch (err) {
    window.fitzToast(err.message, 'error');
  }
});

let pendingLayerIds = (params.get('layers') || '')
  .split(',')
  .map((s) => s.trim())
  .filter(Boolean);

async function restorePendingLayers() {
  if (!currentItem || !catalogItems.length || !pendingLayerIds.length) return;
  const toApply = pendingLayerIds.splice(0, pendingLayerIds.length);
  const byId = new Map(catalogItems.map((i) => [i.listing_id, i]));
  const primarySlot = resolveSlot(currentItem);
  for (const lid of toApply) {
    if (lid === currentItem.listing_id) continue;
    const item = byId.get(lid);
    if (!item) continue;
    const slot = resolveSlot(item);
    if (slot === primarySlot) continue;
    activeLayers.set(slot, { item, blobUrl: null, armAngle: 0 });
  }
  if (activeLayers.size > 0) {
    renderComplementaryControls();
    await reloadExtraLayers();
    if (activeLayers.has('outerwear') && primarySlot === 'top' && useFitted) {
      preview(true, true);
    }
  }
}

function mountItem(item) {
  currentItem = item;
  qs('#tryon-brand').textContent = (currentItem.brand || 'FITZ').toUpperCase();
  const thumb = qs('#tryon-item-image');
  thumb.hidden = false;
  thumb.onerror = () => {
    if (thumb.src !== currentItem.image) thumb.src = currentItem.image;
  };
  thumb.src = currentItem.cutout_url || currentItem.image;
  thumb.alt = currentItem.item_name;
  qs('#tryon-title').textContent = currentItem.item_name;
  qs('#tryon-price').textContent = '$' + Number(currentItem.price || 0).toFixed(2);
  const catParts = [currentItem.category, currentItem.subcategory, currentItem.color].filter(Boolean);
  qs('#tryon-category').textContent = catParts.join(' · ') || 'Apparel';
  qs('#tryon-desc').textContent = currentItem.description || '';
  const gm = currentItem.measurements;
  qs('#tryon-measure').textContent = gm && typeof gm === 'object'
    ? 'Garment measurements (cm): ' + Object.entries(gm).map(([k, v]) => `${k} ${v}`).join(' · ')
    : '';
  qs('#buy-link').href = currentItem.store_url || '#';
  qs('#save-wardrobe-btn').disabled = false;
  renderSizes();
  preview(true, false);
  trackEvent(currentItem.listing_id, 'tryon', selectedSize || bodySize);
  renderComplementaryControls();
  restorePendingLayers();
}

const itemId = params.get('item');
const catalogPromise = fetch('/api/catalog')
  .then((r) => (r.ok ? r.json() : { items: [] }))
  .then((data) => {
    catalogItems = data.items || [];
    renderComplementaryControls();
    restorePendingLayers();
    return catalogItems;
  })
  .catch(() => []);

(itemId
  ? fetch('/api/catalog/' + encodeURIComponent(itemId)).then(async (res) => {
      if (!res.ok) throw new Error('This piece is unavailable.');
      const { item } = await res.json();
      return item;
    })
  : catalogPromise.then((items) => {
      if (!items.length) throw new Error('No published pieces available.');
      const first = items[0];
      try {
        history.replaceState(null, '', '/tryon.html?item=' + encodeURIComponent(first.listing_id));
      } catch (_) {}
      return first;
    })
)
  .then((item) => mountItem(item))
  .catch(() => {
    qs('#tryon-status').textContent = 'This piece is unavailable. Return to the shop to select a published item.';
    qs('#tryon-title').textContent = 'Item not found';
    qs('#purchase-btn').disabled = true;
    qs('#save-wardrobe-btn').disabled = true;
    const thumb = qs('#tryon-item-image');
    if (thumb) thumb.hidden = true;
  });

qs('#save-measure-btn').addEventListener('click', async () => {
  const { measurements: next, anyCustom } = readMeasureInputs();
  measurements = next;
  customMeasurements = anyCustom;
  fillMeasureInputs();
  const loggedIn = Boolean(window.FitzAuth?.user);
  await saveMannequinProfile(anyCustom ? 'Custom measurements saved to your account.' : 'Saved to your account.');
  if (window.fitzToast) {
    window.fitzToast(
      loggedIn
        ? (anyCustom ? 'Measurements saved — refitting mannequin' : 'Measurements saved')
        : 'Measurements applied — refitting mannequin (log in to save)',
      loggedIn ? 'success' : 'info',
    );
  }
  if (useFitted && currentItem) {
    preview(true, true);
    reloadExtraLayers();
  }
});

for (const id of ['#mv-height-in', '#mv-chest-in', '#mv-waist-in', '#mv-hip-in']) {
  qs(id)?.addEventListener('input', () => {
    const { measurements: next, anyCustom } = readMeasureInputs();
    measurements = next;
    customMeasurements = anyCustom;
    updateMeasureReadout();
  });
}

window.FitzAuth.ready.then((user) => {
  if (user) {
    if (!bodyTouched) {
      const prev = bodySize;
      const prevMeasurements = { ...measurements };
      bodySize = user.mannequin || 'M';
      const preset = SIZE_MEASUREMENTS[bodySize] || SIZE_MEASUREMENTS.M;
      if (user.measurements && Object.keys(user.measurements).length) {
        measurements = { ...preset, ...user.measurements };
        customMeasurements = ['height', 'chest', 'waist', 'hip'].some(
          (k) => Number(measurements[k]) !== Number(preset[k]),
        );
      } else {
        measurements = { ...preset };
        customMeasurements = false;
      }
      const measurementsChanged = ['height', 'chest', 'waist', 'hip'].some(
        (k) => Number(measurements[k]) !== Number(prevMeasurements[k]),
      );
      fillMeasureInputs();
      renderBodyOptions();
      qs('#mannequin-stage').dataset.size = bodySize;
      if ((bodySize !== prev || measurementsChanged) && currentItem && useFitted) {
        preview(true, true);
        reloadExtraLayers();
      } else {
        applyDrapeTransform();
      }
    }
    qs('#save-note').textContent = 'Saved to your account (' + user.email + ').';
  } else {
    fillMeasureInputs();
  }
});

renderBodyOptions();
fillMeasureInputs();
qs('#mannequin-stage').dataset.size = bodySize;
