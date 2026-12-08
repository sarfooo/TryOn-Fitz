/**
 * Client-side garment background cleaner (zero dependencies, runs locally in Canvas).
 * Uses corner-seeded flood-fill + feathered edge alpha to strip solid/studio/white/light
 * rectangular backdrops from uploaded garment photos before try-on (GitHub Issue #1).
 */
window.FitzBgRemove = (() => {
  function loadImage(src) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error('Could not read image file'));
      img.src = src;
    });
  }

  async function processDataUrl(dataUrl, { enabled = true, tolerance = 38, maxDim = 1200 } = {}) {
    const img = await loadImage(dataUrl);
    let width = img.naturalWidth || img.width;
    let height = img.naturalHeight || img.height;
    if (!width || !height) return { dataUrl, removedRatio: 0, width: 0, height: 0, cleaned: false };

    if (width > maxDim || height > maxDim) {
      const scale = Math.min(maxDim / width, maxDim / height);
      width = Math.max(1, Math.round(width * scale));
      height = Math.max(1, Math.round(height * scale));
    }

    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    ctx.drawImage(img, 0, 0, width, height);

    if (!enabled) {
      return { dataUrl: canvas.toDataURL('image/png'), removedRatio: 0, width, height, cleaned: false };
    }

    const imageData = ctx.getImageData(0, 0, width, height);
    const data = imageData.data;

    // Sample 4 corners (3x3 average each) to determine dominant studio backdrop color
    function samplePatch(cx, cy) {
      let r = 0, g = 0, b = 0, a = 0, n = 0;
      for (let dy = -1; dy <= 1; dy++) {
        for (let dx = -1; dx <= 1; dx++) {
          const x = Math.min(width - 1, Math.max(0, cx + dx));
          const y = Math.min(height - 1, Math.max(0, cy + dy));
          const idx = (y * width + x) * 4;
          r += data[idx]; g += data[idx + 1]; b += data[idx + 2]; a += data[idx + 3];
          n++;
        }
      }
      return [r / n, g / n, b / n, a / n];
    }

    const corners = [
      samplePatch(1, 1),
      samplePatch(width - 2, 1),
      samplePatch(1, height - 2),
      samplePatch(width - 2, height - 2),
    ];

    // If image already has transparent corners, keep original transparency!
    if (corners.filter((c) => c[3] < 200).length >= 3) {
      return { dataUrl: canvas.toDataURL('image/png'), removedRatio: 0, width, height, cleaned: false, alreadyTransparent: true };
    }

    // Use median-like brightest/closest cluster of corners as backdrop target
    const bgR = corners.reduce((s, c) => s + c[0], 0) / 4;
    const bgG = corners.reduce((s, c) => s + c[1], 0) / 4;
    const bgB = corners.reduce((s, c) => s + c[2], 0) / 4;

    const tol = Math.max(8, Math.min(110, Number(tolerance) || 38));
    const tolSq = tol * tol;
    const featherSq = (tol + 20) * (tol + 20);

    const visited = new Uint8Array(width * height);
    const queue = new Int32Array(width * height);
    let head = 0;
    let tail = 0;

    function colorDistSq(pixelIdx) {
      const i = pixelIdx * 4;
      const dr = data[i] - bgR;
      const dg = data[i + 1] - bgG;
      const db = data[i + 2] - bgB;
      return dr * dr + dg * dg + db * db;
    }

    function trySeed(x, y) {
      const p = y * width + x;
      if (visited[p]) return;
      if (colorDistSq(p) <= tolSq * 1.15) {
        visited[p] = 1;
        queue[tail++] = p;
      }
    }

    for (let x = 0; x < width; x++) {
      trySeed(x, 0);
      trySeed(x, height - 1);
    }
    for (let y = 0; y < height; y++) {
      trySeed(0, y);
      trySeed(width - 1, y);
    }

    let removed = 0;
    while (head < tail) {
      const p = queue[head++];
      const i = p * 4;
      data[i + 3] = 0;
      removed++;

      const x = p % width;
      const y = (p - x) / width;

      const neighbors = [
        x > 0 ? p - 1 : -1,
        x + 1 < width ? p + 1 : -1,
        y > 0 ? p - width : -1,
        y + 1 < height ? p + width : -1,
      ];

      for (let k = 0; k < 4; k++) {
        const np = neighbors[k];
        if (np < 0 || visited[np]) continue;
        const dSq = colorDistSq(np);
        if (dSq <= tolSq) {
          visited[np] = 1;
          queue[tail++] = np;
        } else if (dSq <= featherSq) {
          const ratio = (dSq - tolSq) / Math.max(1, featherSq - tolSq);
          const ni = np * 4;
          data[ni + 3] = Math.round(data[ni + 3] * Math.min(1, Math.max(0, ratio)));
        }
      }
    }

    const total = width * height;
    const removedRatio = removed / total;
    // Safety guard: if flood fill wiped almost everything (>93%), revert
    if (removed === 0 || removedRatio > 0.93) {
      return { dataUrl: canvas.toDataURL('image/png'), removedRatio: 0, width, height, cleaned: false };
    }

    ctx.putImageData(imageData, 0, 0);

    // Trim excess empty transparent margin around the cutout so garment sits nicely on the mannequin
    let minX = width, minY = height, maxX = 0, maxY = 0;
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        if (data[(y * width + x) * 4 + 3] > 20) {
          if (x < minX) minX = x;
          if (x > maxX) maxX = x;
          if (y < minY) minY = y;
          if (y > maxY) maxY = y;
        }
      }
    }

    if (maxX > minX + 12 && maxY > minY + 12) {
      const pad = Math.round(Math.max(maxX - minX, maxY - minY) * 0.04);
      const sx = Math.max(0, minX - pad);
      const sy = Math.max(0, minY - pad);
      const sw = Math.min(width - sx, maxX - minX + 1 + pad * 2);
      const sh = Math.min(height - sy, maxY - minY + 1 + pad * 2);
      const trimmed = document.createElement('canvas');
      trimmed.width = sw;
      trimmed.height = sh;
      trimmed.getContext('2d').drawImage(canvas, sx, sy, sw, sh, 0, 0, sw, sh);
      return {
        dataUrl: trimmed.toDataURL('image/png'),
        removedRatio,
        width: sw,
        height: sh,
        cleaned: true,
      };
    }

    return { dataUrl: canvas.toDataURL('image/png'), removedRatio, width, height, cleaned: true };
  }

  return { processDataUrl };
})();
