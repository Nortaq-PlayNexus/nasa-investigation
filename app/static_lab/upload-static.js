/* Static Upload Lab (client-side) for the GitHub Pages dossier.
 * Builds the Upload section at runtime and runs a JavaScript port of the
 * pipeline's detect -> analyze steps entirely in the browser (no server needed).
 * When the dossier is served by app/server.py, the server-injected Upload Lab is
 * already on the page (#upDrop exists) and this script exits immediately. */
(function () {
  'use strict';
  if (document.getElementById('upDrop')) return;

  /* =====================================================================
   * 1. Detection / analysis engine (port of pipeline/detect.py + analyze.py)
   * ===================================================================== */
  var PIPE = (function () {
    function clamp(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }

    function resizeGray(a, w, h, nw, nh) {
      if (nw === w && nh === h) return a.slice();
      var out = new Float32Array(nw * nh), sx = w / nw, sy = h / nh;
      for (var y = 0; y < nh; y++) {
        var fy = (y + 0.5) * sy - 0.5, y0 = Math.floor(fy), ty = fy - y0;
        var ya = clamp(y0, 0, h - 1), yb = clamp(y0 + 1, 0, h - 1);
        for (var x = 0; x < nw; x++) {
          var fx = (x + 0.5) * sx - 0.5, x0 = Math.floor(fx), tx = fx - x0;
          var xa = clamp(x0, 0, w - 1), xb = clamp(x0 + 1, 0, w - 1);
          var top = a[ya * w + xa] * (1 - tx) + a[ya * w + xb] * tx;
          var bot = a[yb * w + xa] * (1 - tx) + a[yb * w + xb] * tx;
          out[y * nw + x] = top * (1 - ty) + bot * ty;
        }
      }
      return out;
    }

    function boxBlur(a, w, h, size) {
      var pad = Math.floor(size / 2);
      if (pad <= 0) return a.slice();
      var W = w + 2 * pad, H = h + 2 * pad, W1 = W + 1;
      var cs = new Float64Array((W + 1) * (H + 1));
      for (var y = 0; y < H; y++) {
        var sy = clamp(y - pad, 0, h - 1), row = (y + 1) * W1, prev = y * W1, run = 0;
        for (var x = 0; x < W; x++) {
          run += a[sy * w + clamp(x - pad, 0, w - 1)];
          cs[row + x + 1] = cs[prev + x + 1] + run;
        }
      }
      var k = 2 * pad + 1, inv = 1 / (k * k), out = new Float32Array(w * h);
      for (var yy = 0; yy < h; yy++) {
        for (var xx = 0; xx < w; xx++) {
          out[yy * w + xx] = (cs[(yy + k) * W1 + (xx + k)] - cs[yy * W1 + (xx + k)] - cs[(yy + k) * W1 + xx] + cs[yy * W1 + xx]) * inv;
        }
      }
      return out;
    }

    function localContrastField(a, w, h, rin, rout) {
      var pad = rout, W = w + 2 * pad, H = h + 2 * pad, W1 = W + 1;
      var cs = new Float64Array((W + 1) * (H + 1)), cs2 = new Float64Array((W + 1) * (H + 1));
      for (var y = 0; y < H; y++) {
        var sy = clamp(y - pad, 0, h - 1), row = (y + 1) * W1, prev = y * W1, r1 = 0, r2 = 0;
        for (var x = 0; x < W; x++) {
          var v = a[sy * w + clamp(x - pad, 0, w - 1)];
          r1 += v; r2 += v * v;
          cs[row + x + 1] = cs[prev + x + 1] + r1;
          cs2[row + x + 1] = cs2[prev + x + 1] + r2;
        }
      }
      var ko = 2 * rout + 1, ki = 2 * rin + 1, ra = ko * ko - ki * ki, off = rout - rin;
      var out = new Float32Array(w * h);
      for (var yy = 0; yy < h; yy++) {
        for (var xx = 0; xx < w; xx++) {
          var o1 = cs[(yy + ko) * W1 + (xx + ko)] - cs[yy * W1 + (xx + ko)] - cs[(yy + ko) * W1 + xx] + cs[yy * W1 + xx];
          var o2 = cs2[(yy + ko) * W1 + (xx + ko)] - cs2[yy * W1 + (xx + ko)] - cs2[(yy + ko) * W1 + xx] + cs2[yy * W1 + xx];
          var iy = yy + off, ix = xx + off;
          var i1 = cs[(iy + ki) * W1 + (ix + ki)] - cs[iy * W1 + (ix + ki)] - cs[(iy + ki) * W1 + ix] + cs[iy * W1 + ix];
          var i2 = cs2[(iy + ki) * W1 + (ix + ki)] - cs2[iy * W1 + (ix + ki)] - cs2[(iy + ki) * W1 + ix] + cs2[iy * W1 + ix];
          var mean = (o1 - i1) / ra, vr = (o2 - i2) / ra - mean * mean;
          if (vr < 0) vr = 0;
          out[yy * w + xx] = (a[yy * w + xx] - mean) / (Math.sqrt(vr) + 1e-6);
        }
      }
      return out;
    }

    function components(mask, w, h, minSize, detail) {
      var seen = new Uint8Array(w * h), stack = new Int32Array(w * h), out = [];
      for (var start = 0; start < mask.length; start++) {
        if (!mask[start] || seen[start]) continue;
        seen[start] = 1;
        var sp = 0; stack[sp++] = start;
        var count = 0, sum = 0, x0 = w, y0 = h, x1 = -1, y1 = -1;
        while (sp > 0) {
          var idx = stack[--sp], yy = (idx / w) | 0, xx = idx - yy * w;
          count++; sum += detail[idx];
          if (xx < x0) x0 = xx; if (xx > x1) x1 = xx;
          if (yy < y0) y0 = yy; if (yy > y1) y1 = yy;
          // 4-connectivity (matches scipy.ndimage.label default used by the pipeline)
          if (xx > 0 && mask[idx - 1] && !seen[idx - 1]) { seen[idx - 1] = 1; stack[sp++] = idx - 1; }
          if (xx < w - 1 && mask[idx + 1] && !seen[idx + 1]) { seen[idx + 1] = 1; stack[sp++] = idx + 1; }
          if (yy > 0 && mask[idx - w] && !seen[idx - w]) { seen[idx - w] = 1; stack[sp++] = idx - w; }
          if (yy < h - 1 && mask[idx + w] && !seen[idx + w]) { seen[idx + w] = 1; stack[sp++] = idx + w; }
        }
        if (count >= minSize) out.push({ count: count, mean: sum / count, x0: x0, y0: y0, x1: x1, y1: y1 });
      }
      return out;
    }

    function overlap(a, b) {
      var ix0 = Math.max(a.x, b.x), iy0 = Math.max(a.y, b.y);
      var ix1 = Math.min(a.x + a.w, b.x + b.w), iy1 = Math.min(a.y + a.h, b.y + b.h);
      if (ix1 <= ix0 || iy1 <= iy0) return 0;
      return ((ix1 - ix0) * (iy1 - iy0)) / Math.min(a.w * a.h, b.w * b.h);
    }

    function detect(gray, w0, h0, p) {
      var found = [], scales = p.scales.slice().sort(function (a, b) { return b - a; });
      for (var si = 0; si < scales.length; si++) {
        var scale = scales[si];
        var sw = Math.max(8, Math.floor(w0 / scale)), sh = Math.max(8, Math.floor(h0 / scale));
        if (sw * sh > 12000000) continue;
        var a = resizeGray(gray, w0, h0, sw, sh);
        var detail;
        if (p.method === 'annulus') {
          var field = localContrastField(a, sw, sh, p.rin, p.rout);
          detail = new Float32Array(field.length);
          for (var i = 0; i < field.length; i++) detail[i] = Math.abs(field[i]);
        } else {
          var smooth = boxBlur(a, sw, sh, 9);
          detail = new Float32Array(a.length);
          for (var j = 0; j < a.length; j++) detail[j] = Math.abs(a[j] - smooth[j]);
        }
        var sum = 0, sum2 = 0;
        for (var k = 0; k < detail.length; k++) { sum += detail[k]; sum2 += detail[k] * detail[k]; }
        var dmean = sum / detail.length, dstd = Math.sqrt(Math.max(0, sum2 / detail.length - dmean * dmean)) + 1e-6;
        var thr = dmean + p.z * dstd;
        var mask = new Uint8Array(detail.length);
        for (var m = 0; m < detail.length; m++) if (detail[m] > thr) mask[m] = 1;
        var comps = components(mask, sw, sh, p.min_size, detail);
        for (var c = 0; c < comps.length; c++) {
          var co = comps[c], bw = co.x1 - co.x0 + 1, bh = co.y1 - co.y0 + 1;
          var x = Math.min(co.x0 * scale, Math.max(0, w0 - 1)), y = Math.min(co.y0 * scale, Math.max(0, h0 - 1));
          found.push({
            scale: scale, x: x, y: y,
            w: Math.max(1, Math.min(bw * scale, w0 - x)), h: Math.max(1, Math.min(bh * scale, h0 - y)),
            fill: Math.round((co.count / (bw * bh)) * 1000) / 1000,
            score: Math.round(((co.mean - dmean) / dstd) * 100) / 100
          });
        }
      }
      found.sort(function (a, b) { return a.scale - b.scale; });
      var kept = [];
      for (var q = 0; q < found.length; q++) {
        var hit = false;
        for (var r = 0; r < kept.length; r++) if (overlap(found[q], kept[r]) > 0.5) { hit = true; break; }
        if (!hit) kept.push(found[q]);
      }
      return kept;
    }

    function percentile(arr, q) {
      var s = Array.prototype.slice.call(arr).sort(function (a, b) { return a - b; });
      if (!s.length) return 0;
      var idx = (s.length - 1) * q, lo = Math.floor(idx), hi = Math.ceil(idx);
      return s[lo] + (s[hi] - s[lo]) * (idx - lo);
    }

    function cropWindow(gray, W, H, row, maxCrop) {
      var x = row.x, y = row.y, w = row.w, h = row.h, margin = Math.floor(0.5 * Math.max(w, h));
      var x0 = Math.max(0, x - margin), y0 = Math.max(0, y - margin);
      var x1 = Math.min(W, x + w + margin), y1 = Math.min(H, y + h + margin);
      var cw = x1 - x0, ch = y1 - y0;
      var crop = new Float32Array(cw * ch);
      for (var yy = 0; yy < ch; yy++) {
        var src = (y0 + yy) * W + x0;
        crop.set(gray.subarray(src, src + cw), yy * cw);
      }
      var scale = 1.0;
      if (cw > maxCrop || ch > maxCrop) {
        scale = maxCrop / Math.max(cw, ch);
        var nw = Math.max(8, Math.floor(cw * scale)), nh = Math.max(8, Math.floor(ch * scale));
        crop = resizeGray(crop, cw, ch, nw, nh);
        cw = nw; ch = nh;
      }
      var fx = clamp(Math.floor((x - x0) * scale), 0, cw - 1), fy = clamp(Math.floor((y - y0) * scale), 0, ch - 1);
      var fw = clamp(Math.max(1, Math.floor(w * scale)), 1, cw - fx), fh = clamp(Math.max(1, Math.floor(h * scale)), 1, ch - fy);
      return { crop: crop, cw: cw, ch: ch, fx: fx, fy: fy, fw: fw, fh: fh, scale: scale };
    }

    function measure(win) {
      var crop = win.crop, cw = win.cw, fx = win.fx, fy = win.fy, fw = win.fw, fh = win.fh;
      var fgN = fw * fh, bgN = cw * win.ch - fgN;
      if (fgN <= 0 || bgN <= 0) return { polarity: 'bright', contrast: 0, sat_frac: 0, dark_frac: 0, texture: 0, column_smear: 0, smear_narrow: false };
      var fgSum = 0, fgSq = 0, bgSum = 0, bgSq = 0, sat = 0, dark = 0;
      for (var y = 0; y < win.ch; y++) {
        for (var x = 0; x < cw; x++) {
          var v = crop[y * cw + x];
          if (x >= fx && x < fx + fw && y >= fy && y < fy + fh) {
            fgSum += v; fgSq += v * v;
            if (v >= 253) sat++;
            if (v <= 2) dark++;
          } else { bgSum += v; bgSq += v * v; }
        }
      }
      var fgMean = fgSum / fgN, bgMean = bgSum / bgN;
      var bgVar = Math.max(0, bgSq / bgN - bgMean * bgMean), bgStd = Math.sqrt(bgVar);
      var fgVar = Math.max(0, fgSq / fgN - fgMean * fgMean);
      // column-smear probe
      var pSum = 0, pN = 0, rSum = 0, rSq = 0, rN = 0;
      for (var y2 = 0; y2 < win.ch; y2++) {
        for (var x2 = 0; x2 < cw; x2++) {
          var v2 = crop[y2 * cw + x2], inCol = x2 >= fx && x2 < fx + fw, inBox = inCol && y2 >= fy && y2 < fy + fh;
          if (inCol && !inBox) { pSum += v2; pN++; }
          if (!inCol && !(y2 >= fy && y2 < fy + fh)) { rSum += v2; rSq += v2 * v2; rN++; }
        }
      }
      var smear = 0;
      if (pN >= 16 && rN >= 16) {
        var rMean = rSum / rN, rStd = Math.sqrt(Math.max(0, rSq / rN - rMean * rMean));
        smear = Math.round((Math.abs(pSum / pN - rMean) / (rStd + 1e-6)) * 100) / 100;
      }
      return {
        polarity: fgMean >= bgMean ? 'bright' : 'dark',
        contrast: Math.round((Math.abs(fgMean - bgMean) / (bgStd + 1e-6)) * 100) / 100,
        sat_frac: Math.round((sat / fgN) * 1000) / 1000,
        dark_frac: Math.round((dark / fgN) * 1000) / 1000,
        texture: Math.round(Math.sqrt(fgVar) * 10) / 10,
        column_smear: smear,
        smear_narrow: fw <= Math.max(6, Math.floor(0.1 * cw))
      };
    }

    function edgeSharpness(win) {
      var crop = win.crop, cw = win.cw, ch = win.ch;
      if (cw < 2 || ch < 2) return 0;
      var n = cw * ch, mean = 0, i;
      for (i = 0; i < n; i++) mean += crop[i];
      mean /= n;
      var variance = 0;
      for (i = 0; i < n; i++) variance += (crop[i] - mean) * (crop[i] - mean);
      var std = Math.sqrt(variance / n) + 1e-6;
      var vals = [];
      for (var y = win.fy; y < win.fy + win.fh && y < ch; y++) {
        var ya = y > 0 ? y - 1 : y, yb = y < ch - 1 ? y + 1 : y;
        for (var x = win.fx; x < win.fx + win.fw && x < cw; x++) {
          var xa = x > 0 ? x - 1 : x, xb = x < cw - 1 ? x + 1 : x;
          var gx = (crop[y * cw + xb] - crop[y * cw + xa]) / (xb - xa || 1);
          var gy = (crop[yb * cw + x] - crop[ya * cw + x]) / (yb - ya || 1);
          vals.push(Math.abs(gx) + Math.abs(gy));
        }
      }
      if (!vals.length) return 0;
      return Math.round((percentile(vals, 0.95) / std) * 10000) / 10000;
    }

    function contrastStability(win) {
      var crop = win.crop, cw = win.cw, ch = win.ch;
      var cx = win.fx + win.fw / 2, cy = win.fy + win.fh / 2, vals = [];
      var mults = [0.8, 1.0, 1.25];
      for (var m = 0; m < mults.length; m++) {
        var w = Math.min(cw, Math.max(1, Math.round(win.fw * mults[m]))), h = Math.min(ch, Math.max(1, Math.round(win.fh * mults[m])));
        var x0 = clamp(Math.round(cx - w / 2), 0, cw - w), y0 = clamp(Math.round(cy - h / 2), 0, ch - h);
        var fgN = w * h, bgN = cw * ch - fgN;
        if (fgN < 4 || bgN < 4) continue;
        var fs = 0, bs = 0, bq = 0;
        for (var y = 0; y < ch; y++) for (var x = 0; x < cw; x++) {
          var v = crop[y * cw + x];
          if (x >= x0 && x < x0 + w && y >= y0 && y < y0 + h) fs += v; else { bs += v; bq += v * v; }
        }
        var bm = bs / bgN, bstd = Math.sqrt(Math.max(0, bq / bgN - bm * bm));
        if (bstd <= 1e-9) continue;
        vals.push(Math.abs(fs / fgN - bm) / (bstd + 1e-6));
      }
      if (vals.length < 2) return 0;
      var mean = vals.reduce(function (a, b) { return a + b; }, 0) / vals.length;
      if (mean <= 1e-9) return 0;
      var vr = vals.reduce(function (a, b) { return a + (b - mean) * (b - mean); }, 0) / vals.length;
      return Math.round(Math.max(0, 1 - Math.sqrt(vr) / mean) * 10000) / 10000;
    }

    function artifactFlags(f) {
      var flags = {};
      if (f.aspect >= 4 && (f.w <= 12 || f.h <= 12)) flags.streak = 'thin, elongated: likely bad column/row, seam, or cosmic-ray trail';
      if (f.area_px <= 800 && f.sat_frac >= 0.3 && f.contrast >= 3) flags.hot_pixel = 'tiny, saturated, high contrast: likely hot pixel / cosmic ray hit';
      if (f.area_px < 1500 && f.aspect < 3) flags.small_blob = 'small, isolated: too few pixels to distinguish surface feature from sensor noise';
      if ((f.on_grid8 && f.fill <= 0.3) || (f.fill <= 0.12 && f.aspect < 3)) flags.compression = 'sparse/boxy, aligned to 8px grid: likely JPEG/JP2 compression artifact';
      if (f.sat_frac >= 0.5) flags.saturation = 'more than half the region is blown out: highlight clipping, not structure';
      if (f.near_edge) flags.edge_artifact = 'touches image border: possible calibration strip / edge effect';
      if (f.dark_band) flags.dark_band = 'near-dark at top/bottom edge: HiRISE trailing-edge dark band artifact';
      if (f.aspect >= 4 && f.area_px >= 50000) flags.elongated_large = 'large thin region: likely ridgeline/scan artifact rather than discrete object';
      if (f.smear_narrow && f.column_smear >= 2.0) flags.column_smear = 'narrow column stays bright/dark beyond the box: CCD smear/blooming or a dead column, not an object';
      if (f.in_corner) flags.corner = 'in image corner: vignetting / calibration corner territory';
      return flags;
    }

    function interestScore(f, flags) {
      var score = 35.0 * Math.min(f.contrast / 4.0, 1.0);
      score += 15.0 * Math.min(f.area_px / 30000.0, 1.0);
      score += 15.0 * (1.0 - Math.min((f.aspect - 1) / 9.0, 1.0));
      if (!f.near_edge) score += 10.0;
      if (f.sat_frac < 0.3) score += 10.0;
      Object.keys(flags).forEach(function (flag) {
        score -= flag === 'streak' ? 30.0 : (flag === 'small_blob' ? 15.0 : 20.0);
      });
      return Math.round(Math.max(0, Math.min(100, score)) * 10) / 10;
    }

    function analyzeRow(row, gray, W, H) {
      var win = cropWindow(gray, W, H, row, 256);
      var m = measure(win);
      var f = {
        contrast: m.contrast, polarity: m.polarity, sat_frac: m.sat_frac, dark_frac: m.dark_frac,
        texture: m.texture, column_smear: m.column_smear, smear_narrow: m.smear_narrow,
        area_px: row.w * row.h, aspect: Math.round((Math.max(row.w, row.h) / Math.max(1, Math.min(row.w, row.h))) * 100) / 100,
        fill: row.fill, x: row.x, y: row.y, w: row.w, h: row.h,
        fx: win.fx, fy: win.fy, fw: win.fw, fh: win.fh
      };
      f.on_grid8 = Math.min(row.x % 8, 8 - (row.x % 8)) <= 2 && Math.min(row.y % 8, 8 - (row.y % 8)) <= 2;
      f.edge_sharpness = edgeSharpness(win);
      f.contrast_stability = contrastStability(win);
      f.near_edge = row.x <= 1 || row.y <= 1 || row.x + row.w >= W - 1 || row.y + row.h >= H - 1;
      f.dark_band = f.dark_frac >= 0.9 && (row.y <= 0.02 * H || row.y + row.h >= 0.98 * H);
      var cx = row.x + row.w / 2, cy = row.y + row.h / 2;
      var cd = Math.min(Math.hypot(cx, cy), Math.hypot(cx - W, cy), Math.hypot(cx, cy - H), Math.hypot(cx - W, cy - H));
      f.in_corner = cd <= 0.07 * Math.hypot(W, H);
      var flags = artifactFlags(f);
      var hasSoft = Object.keys(flags).some(function (k) { return k !== 'small_blob'; });
      var cls = hasSoft ? 1 : 2;
      var verdict = Object.keys(flags).length
        ? 'Artifact: ' + Object.keys(flags).map(function (k) { return flags[k]; }).join('; ')
        : 'Candidate surface feature - evidence class ' + cls + ' (weak, single acquisition)';
      return { row: row, feats: f, flags: flags, flagNames: Object.keys(flags), cls: cls, verdict: verdict, score: interestScore(f, flags), win: win };
    }

    function unsharp(a, w, h, amount) {
      var blur = boxBlur(a, w, h, 5), out = new Float32Array(a.length);
      for (var i = 0; i < a.length; i++) out[i] = clamp(a[i] + amount * (a[i] - blur[i]), 0, 255);
      return out;
    }

    function enhanceVariants(crop, w, h) {
      var lo = percentile(crop, 0.005), hi = percentile(crop, 0.995);
      if (hi - lo < 1) hi = lo + 1;
      var n = crop.length, i, stretch = new Float32Array(n);
      for (i = 0; i < n; i++) stretch[i] = clamp((crop[i] - lo) * (255 / (hi - lo)), 0, 255);
      return { stretch: stretch, upscale: unsharp(stretch, w, h, 1.8) };
    }

    function analyze(gray, w, h, p, originalCanvas) {
      var t0 = performance.now();
      var cands = detect(gray, w, h, p);
      var result = { candidates: cands.length, top: [], all_boxes: cands.slice(0, 50), width: w, height: h, params: p, elapsed_ms: 0, marked: null, strip: null };
      // overlay canvas
      var mk = document.createElement('canvas'); mk.width = w; mk.height = h;
      var mctx = mk.getContext('2d');
      mctx.drawImage(originalCanvas, 0, 0, w, h);
      if (!cands.length) {
        result.message = 'No anomalies above threshold. Expected for most imagery.';
        result.marked = mk.toDataURL('image/png');
        result.elapsed_ms = Math.round(performance.now() - t0);
        return result;
      }
      var evaluated = [];
      for (var i = 0; i < cands.length; i++) {
        try { evaluated.push(analyzeRow(cands[i], gray, w, h)); } catch (e) {}
      }
      evaluated.sort(function (a, b) { return b.score - a.score; });
      var top = evaluated.slice(0, 3);
      mctx.lineWidth = 2; mctx.font = 'bold 13px monospace'; mctx.textBaseline = 'bottom';
      for (var j = 0; j < top.length; j++) {
        var r = top[j].row;
        mctx.strokeStyle = '#ff2020'; mctx.strokeRect(r.x + 0.5, r.y + 0.5, r.w, r.h);
        mctx.fillStyle = '#ff2020'; mctx.fillText(Math.round(top[j].score) + '%', Math.max(0, r.x), Math.max(12, r.y - 3));
      }
      result.marked = mk.toDataURL('image/png');
      result.top = top.map(function (e) {
        return { score: e.score, cls: e.cls, verdict: e.verdict, flags: e.flagNames, flags_detail: e.flags, feats: e.feats, box: e.row };
      });
      // enhancement strip of top candidate
      try { result.strip = makeStrip(top[0]); } catch (e) { result.strip = null; }
      result.elapsed_ms = Math.round(performance.now() - t0);
      return result;
    }

    function makeStrip(entry) {
      var win = entry.win, cw = win.cw, ch = win.ch, crop = win.crop;
      var v = enhanceVariants(crop, cw, ch);
      var H = 256, tiles = [v.stretch, v.upscale, v.stretch];
      // tiles: stretch | residual (crop - blur) | upscale
      var resid = new Float32Array(crop.length);
      var bg = boxBlur(crop, cw, ch, Math.max(5, Math.min(65, Math.floor(Math.min(cw, ch) / 2))));
      for (var i = 0; i < crop.length; i++) resid[i] = crop[i] - bg[i];
      var rlo = percentile(resid, 0.02), rhi = percentile(resid, 0.98);
      if (rhi - rlo < 1) rhi = rlo + 1;
      for (var j = 0; j < resid.length; j++) resid[j] = clamp((resid[j] - rlo) * (255 / (rhi - rlo)), 0, 255);
      tiles = [v.stretch, resid, v.upscale];
      var scale = H / ch, tileW = Math.max(1, Math.round(cw * scale));
      var strip = document.createElement('canvas'); strip.width = tileW * 3; strip.height = H;
      var sctx = strip.getContext('2d'); sctx.imageSmoothingEnabled = true; sctx.imageSmoothingQuality = 'high';
      for (var t = 0; t < 3; t++) {
        var tc = document.createElement('canvas'); tc.width = cw; tc.height = ch;
        var tctx = tc.getContext('2d'), img = tctx.createImageData(cw, ch);
        for (var p = 0, q = 0; p < tiles[t].length; p++, q += 4) {
          var val = Math.max(0, Math.min(255, Math.round(tiles[t][p])));
          img.data[q] = val; img.data[q + 1] = val; img.data[q + 2] = val; img.data[q + 3] = 255;
        }
        tctx.putImageData(img, 0, 0);
        sctx.drawImage(tc, 0, 0, cw, ch, t * tileW, 0, tileW, H);
      }
      // box on each tile
      var fx = Math.round(win.fx * scale), fy = Math.round(win.fy * scale), fw = Math.max(1, Math.round(win.fw * scale)), fh = Math.max(1, Math.round(win.fh * scale));
      var lw = Math.min(fw, fh) >= 8 ? 2 : 1;
      sctx.strokeStyle = '#ff2828'; sctx.lineWidth = lw;
      for (var k = 0; k < 3; k++) sctx.strokeRect(k * tileW + fx + 0.5, fy + 0.5, fw, fh);
      return strip.toDataURL('image/jpeg', 0.9);
    }

    return { analyze: analyze, decodeGray: function (imageData) {
      var d = imageData.data, n = imageData.width * imageData.height, g = new Float32Array(n);
      for (var i = 0, p = 0; i < n; i++, p += 4) g[i] = 0.299 * d[p] + 0.587 * d[p + 1] + 0.114 * d[p + 2];
      return g;
    } };
  })();

  /* =====================================================================
   * 2. DOM: build the Upload Lab section (same markup/classes as local lab)
   * ===================================================================== */
  var SECTION = [
    "<section id='upload' class='in'><div class='wrap'>",
    "  <div class='sec-head'><h2>Upload Lab</h2><span class='hint'>runs in your browser &middot; detect &rarr; analyze on your own image &middot; nothing is uploaded anywhere</span></div>",
    "  <p class='up-lead'>Have your own Mars, lunar or other imagery? Drop one or more images below (or paste with Ctrl+V) and a browser port of the",
    "  dossier's detect &rarr; analyze pipeline flags local-contrast candidates, scores them, and boxes what it finds. Tune the detector on the right;",
    "  results stay in this browser (<b>My Uploads</b>). For the full temporal/statistical pipeline, run the facility locally from the repository.</p>",
    "  <div class='up-layout'>",
    "    <div class='up-drop' id='upDrop' role='button' tabindex='0' aria-label='Drop images here or click to choose files to analyze'>",
    "      <input type='file' id='upFile' accept='image/png,image/jpeg,image/webp,image/tiff,image/bmp,image/gif,.tif,.tiff' multiple hidden>",
    "      <div class='up-drop-ico' aria-hidden='true'>&#8682;</div>",
    "      <div class='up-drop-t'>Drop images here</div>",
    "      <div class='up-drop-s'>or click to browse &middot; PNG &middot; JPG &middot; WebP &middot; TIFF &middot; BMP &middot; GIF &middot; multiple files OK</div>",
    "      <div class='up-file' id='upFileInfo' hidden></div>",
    "      <div class='up-queue' id='upQueue' hidden></div>",
    "      <div class='up-preview' id='upPreview' hidden><img id='upPreviewImg' alt='Local preview of the image being analyzed'></div>",
    "    </div>",
    "    <div class='up-side'>",
    "      <div class='up-status' id='upStatus' data-state='idle' aria-live='polite'>",
    "        <div class='up-status-head'><span class='up-status-k' id='upStatusK'>PIPELINE // IDLE</span><span class='up-status-t' id='upStatusT'></span></div>",
    "        <div class='up-status-v' id='upStatusText'>Awaiting intake &mdash; drop, browse or paste (Ctrl+V) an image.</div>",
    "        <div class='up-meter' aria-hidden='true'><span id='upMeter'></span></div>",
    "        <div class='up-err' id='upErr' role='alert' hidden></div>",
    "      </div>",
    "      <div class='up-settings' id='upSettings'>",
    "        <div class='up-set-head'><span>DETECTOR SETTINGS</span><button type='button' class='up-linkish' id='upResetSettings'>reset defaults</button></div>",
    "        <div class='up-set-grid'>",
    "          <label class='up-field' for='upMethod'>method",
    "            <select id='upMethod'><option value='box'>box blur (default)</option><option value='annulus'>annulus ring</option></select>",
    "          </label>",
    "          <label class='up-field' for='upZ'>sensitivity z <b id='upZVal'>3.0</b>",
    "            <input type='range' id='upZ' min='1.5' max='6' step='0.1' value='3'>",
    "          </label>",
    "          <label class='up-field' for='upMinSize'>min size <b id='upMinSizeVal'>12 px</b>",
    "            <input type='range' id='upMinSize' min='4' max='200' step='2' value='12'>",
    "          </label>",
    "          <div class='up-field'>scales",
    "            <div class='up-scales' id='upScales' role='group' aria-label='Detection scales'>",
    "              <label><input type='checkbox' value='1' checked> 1&times;</label>",
    "              <label><input type='checkbox' value='2' checked> 2&times;</label>",
    "              <label><input type='checkbox' value='4' checked> 4&times;</label>",
    "              <label><input type='checkbox' value='8'> 8&times;</label>",
    "            </div>",
    "          </div>",
    "        </div>",
    "        <div class='up-set-note'>lower z = more candidates (noisier) &middot; annulus compares each pixel to a surrounding ring &middot; browser port: results are an in-browser estimate, not the full adjudication pipeline</div>",
    "      </div>",
    "    </div>",
    "  </div>",
    "  <div id='upResult' class='up-result' hidden></div>",
    "  <div class='up-history' id='upHistoryWrap' hidden>",
    "    <div class='up-hist-head'>",
    "      <span class='up-hist-title'>MY UPLOADS &middot; THIS BROWSER</span>",
    "      <input type='search' id='upHistQ' class='up-hist-q' placeholder='Filter uploads&hellip;' aria-label='Filter saved uploads' autocomplete='off' spellcheck='false'>",
    "      <select id='upHistSort' class='up-hist-sort' aria-label='Sort saved uploads'>",
    "        <option value='newest'>newest first</option><option value='oldest'>oldest first</option><option value='score'>top score</option><option value='candidates'>most candidates</option><option value='name'>file name</option>",
    "      </select>",
    "      <span class='up-hist-count' id='upHistCount'></span>",
    "    </div>",
    "    <div id='upHistory' class='up-hist-grid'></div>",
    "  </div>",
    "  <div class='up-lightbox' id='upLb' hidden role='dialog' aria-modal='true' aria-label='Enlarged result image'>",
    "    <button type='button' class='up-lb-x' id='upLbClose' aria-label='Close enlarged image'>&times;</button>",
    "    <figure class='up-lb-fig'><img id='upLbImg' alt=''><figcaption id='upLbCap'></figcaption></figure>",
    "  </div>",
    "</div></section>"
  ].join("\n");

  function mount() {
    if (document.getElementById('upDrop')) return;
    var host = document.createElement('div');
    host.innerHTML = SECTION;
    var section = host.firstElementChild;
    var explorer = document.getElementById('explorer');
    if (explorer && explorer.parentNode) explorer.parentNode.insertBefore(section, explorer);
    else { var main = document.getElementById('main') || document.body; main.insertBefore(section, main.firstChild); }
    var nl = document.getElementById('primary-nav');
    if (nl && !nl.querySelector("a[href='#upload']")) {
      var a = document.createElement('a');
      a.href = '#upload'; a.setAttribute('role', 'menuitem'); a.textContent = 'Upload';
      var ov = nl.querySelector("a[href='#overview']");
      if (ov && ov.nextSibling) nl.insertBefore(a, ov.nextSibling); else nl.appendChild(a);
      a.addEventListener('click', function () {
        if (nl.classList.contains('open')) {
          nl.classList.remove('open');
          var nt = document.querySelector('.nav-toggle'); if (nt) nt.setAttribute('aria-expanded', 'false');
        }
      });
    }
    var hb = document.querySelector(".hero a.btn.primary[href='#explorer']");
    if (hb && hb.parentNode && !document.querySelector(".hero a[href='#upload']")) {
      var b = document.createElement('a');
      b.className = 'btn'; b.href = '#upload'; b.textContent = 'Upload an image \u2191';
      hb.parentNode.insertBefore(b, hb.nextSibling);
    }
  }

  /* =====================================================================
   * 3. Browser vault (IndexedDB) for My Uploads
   * ===================================================================== */
  var DB_NAME = 'nasa_upload_lab', STORE = 'uploads', memStore = [], dbPromise = null, idbOk = true;
  function openDB() {
    if (dbPromise) return dbPromise;
    dbPromise = new Promise(function (resolve, reject) {
      if (!window.indexedDB) { reject(new Error('IndexedDB unavailable')); return; }
      var req;
      try { req = indexedDB.open(DB_NAME, 1); } catch (e) { reject(e); return; }
      req.onupgradeneeded = function () {
        var db = req.result;
        if (!db.objectStoreNames.contains(STORE)) db.createObjectStore(STORE, { keyPath: 'id' });
      };
      req.onsuccess = function () { resolve(req.result); };
      req.onerror = function () { reject(req.error || new Error('IndexedDB open failed')); };
    });
    return dbPromise;
  }
  function idbAll() {
    return openDB().then(function (db) {
      return new Promise(function (resolve, reject) {
        var out = [], tx = db.transaction(STORE, 'readonly'), req = tx.objectStore(STORE).openCursor();
        req.onsuccess = function () {
          var cur = req.result;
          if (cur) { out.push(cur.value); cur.continue(); } else resolve(out);
        };
        req.onerror = function () { reject(req.error); };
      });
    });
  }
  function idbPut(rec) {
    return openDB().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(STORE, 'readwrite');
        tx.objectStore(STORE).put(rec);
        tx.oncomplete = function () { resolve(rec); };
        tx.onerror = function () { reject(tx.error || new Error('IndexedDB write failed')); };
        tx.onabort = function () { reject(tx.error || new Error('IndexedDB write aborted (quota?)')); };
      });
    });
  }
  function idbDelete(id) {
    return openDB().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(STORE, 'readwrite');
        tx.objectStore(STORE).delete(id);
        tx.oncomplete = function () { resolve(); };
        tx.onerror = function () { reject(tx.error); };
      });
    });
  }

  /* =====================================================================
   * 4. UI controller
   * ===================================================================== */
  function start() {
    mount();
    var drop = document.getElementById('upDrop');
    if (!drop) return;
    function $(id) { return document.getElementById(id); }
    var fileIn = $('upFile'), fileInfo = $('upFileInfo'), queueEl = $('upQueue');
    var preview = $('upPreview'), previewImg = $('upPreviewImg');
    var statusBox = $('upStatus'), statusK = $('upStatusK'), statusT = $('upStatusT');
    var statusText = $('upStatusText'), errBox = $('upErr');
    var result = $('upResult');
    var histWrap = $('upHistoryWrap'), histEl = $('upHistory'), histCount = $('upHistCount');
    var histQ = $('upHistQ'), histSort = $('upHistSort');
    var lb = $('upLb'), lbImg = $('upLbImg'), lbCap = $('upLbCap'), lbClose = $('upLbClose');
    var methodSel = $('upMethod'), zRange = $('upZ'), zVal = $('upZVal');
    var minRange = $('upMinSize'), minVal = $('upMinSizeVal');
    var scalesBox = $('upScales'), resetSet = $('upResetSettings');

    var MAX_BYTES = 30 * 1024 * 1024;
    var SETTINGS_KEY = 'nasa_upload_lab_static_v3';
    var DEFAULTS = { method: 'box', z: 3.0, minSize: 12, scales: [1, 2, 4] };
    var state = { busy: false, queue: [], current: null, previewUrl: null, last: null, curKey: null, histTimer: null, copyTimer: null };

    function esc(s) {
      return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
      });
    }
    function kb(n) { n = Number(n) || 0; return n >= 1048576 ? (n / 1048576).toFixed(2) + ' MB' : (n / 1024).toFixed(1) + ' KB'; }
    function num(v, d) { var x = Number(v); return isFinite(x) ? Math.round(x * 100) / 100 : (d == null ? '\u2014' : d); }
    function when(iso) { if (!iso) return ''; var d = new Date(iso); return isNaN(d.getTime()) ? String(iso) : d.toLocaleString(); }

    /* settings */
    function loadSettings() {
      var s = { method: DEFAULTS.method, z: DEFAULTS.z, minSize: DEFAULTS.minSize, scales: DEFAULTS.scales.slice() };
      try {
        var raw = localStorage.getItem(SETTINGS_KEY);
        if (raw) {
          var p = JSON.parse(raw) || {};
          if (p.method === 'box' || p.method === 'annulus') s.method = p.method;
          if (isFinite(Number(p.z))) s.z = Math.min(6, Math.max(1.5, Math.round(Number(p.z) * 10) / 10));
          if (isFinite(Number(p.minSize))) s.minSize = Math.min(200, Math.max(4, Math.round(Number(p.minSize) / 2) * 2));
          if (Object.prototype.toString.call(p.scales) === '[object Array]') {
            var sc = p.scales.map(Number).filter(function (x) { return [1, 2, 4, 8].indexOf(x) >= 0; });
            if (sc.length) s.scales = sc;
          }
        }
      } catch (e) {}
      return s;
    }
    function applySettings(s) {
      methodSel.value = s.method; zRange.value = String(s.z); zVal.textContent = Number(s.z).toFixed(1);
      minRange.value = String(s.minSize); minVal.textContent = s.minSize + ' px';
      Array.prototype.forEach.call(scalesBox.querySelectorAll('input[type=checkbox]'), function (cb) { cb.checked = s.scales.indexOf(Number(cb.value)) >= 0; });
    }
    function readSettings() {
      var sc = [];
      Array.prototype.forEach.call(scalesBox.querySelectorAll('input[type=checkbox]'), function (cb) { if (cb.checked) sc.push(Number(cb.value)); });
      if (!sc.length) sc = [1];
      return {
        method: methodSel.value === 'annulus' ? 'annulus' : 'box',
        z: Math.round(Number(zRange.value) * 10) / 10 || 3.0,
        minSize: parseInt(minRange.value, 10) || 12,
        scales: sc.sort(function (a, b) { return a - b; })
      };
    }
    function saveSettings(s) { try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(s)); } catch (e) {} }
    function settingsLabel(s) { return s.method + ' \u00b7 z ' + Number(s.z).toFixed(1) + ' \u00b7 scales ' + s.scales.join(',') + ' \u00b7 min ' + s.minSize + ' px'; }
    function onSettingsChanged() {
      var s = readSettings();
      zVal.textContent = s.z.toFixed(1); minVal.textContent = s.minSize + ' px';
      saveSettings(s);
    }
    applySettings(loadSettings());
    methodSel.addEventListener('change', onSettingsChanged);
    zRange.addEventListener('input', onSettingsChanged);
    minRange.addEventListener('input', onSettingsChanged);
    scalesBox.addEventListener('change', onSettingsChanged);
    resetSet.addEventListener('click', function () { applySettings(DEFAULTS); saveSettings(DEFAULTS); });

    function setStatus(kind, key, text, right) {
      statusBox.setAttribute('data-state', kind);
      statusK.textContent = key; statusText.textContent = text;
      if (statusT) statusT.textContent = right || '';
    }
    function showError(msg) { errBox.hidden = false; errBox.textContent = msg; }
    function clearError() { errBox.hidden = true; errBox.textContent = ''; }
    function clearPreview() {
      if (state.previewUrl) { try { URL.revokeObjectURL(state.previewUrl); } catch (e) {} state.previewUrl = null; }
      preview.hidden = true; previewImg.removeAttribute('src');
    }
    function showPreview(file) {
      clearPreview();
      if (!file || !window.URL || !URL.createObjectURL) return;
      try { state.previewUrl = URL.createObjectURL(file); previewImg.src = state.previewUrl; preview.hidden = false; } catch (e) { clearPreview(); }
    }

    /* lightbox */
    function openLb(src, cap) {
      if (!src) return;
      lbImg.src = src; lbImg.alt = cap || 'Enlarged result image'; lbCap.textContent = cap || '';
      lb.hidden = false;
      try { lbClose.focus(); } catch (e) {}
    }
    function closeLb() { if (lb.hidden) return; lb.hidden = true; lbImg.removeAttribute('src'); }
    lbClose.addEventListener('click', closeLb);
    lb.addEventListener('click', function (e) { if (e.target === lb) closeLb(); });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !lb.hidden) closeLb(); });

    /* result rendering */
    function flagsHtml(flags) {
      if (!flags || !flags.length) return '';
      return flags.map(function (f) { return "<span class='up-tag up-tag-warn'>" + esc(f) + '</span>'; }).join('');
    }
    function candHtml(t, i) {
      var f = t.feats || {}, box = t.box ? (' &middot; box ' + esc(t.box.w) + '&times;' + esc(t.box.h) + ' @ (' + esc(t.box.x) + ', ' + esc(t.box.y) + ')') : '';
      return "<div class='up-cand'><div class='up-cand-rank'>#" + (i + 1) + "</div><div class='up-cand-main'>"
        + "<div class='up-cand-top'><span class='up-cand-score'>score " + num(t.score) + '</span>'
        + "<span class='up-tag'>evidence class " + esc(t.cls) + '</span>' + flagsHtml(t.flags) + '</div>'
        + "<div class='up-cand-verdict'>" + esc(t.verdict || '') + '</div>'
        + "<div class='up-cand-metrics'>contrast " + num(f.contrast) + ' &middot; area ' + num(f.area_px, '?') + ' px &middot; aspect ' + num(f.aspect, '?')
        + ' &middot; polarity ' + esc(f.polarity || '?') + ' &middot; fill ' + num(f.fill) + box + '</div></div></div>';
    }
    function paramsSummary(r, saved) {
      var p = (r && r.params) || (saved && saved.params) || null;
      if (p && p.method) return p.method + ' \u00b7 z ' + Number(p.z).toFixed(1) + ' \u00b7 scales ' + (p.scales || []).join(',') + ' \u00b7 min ' + p.min_size + ' px';
      return settingsLabel(readSettings());
    }
    function download(name, href, revoke) {
      var a = document.createElement('a');
      a.href = href; a.download = name; a.style.display = 'none';
      document.body.appendChild(a); a.click(); document.body.removeChild(a);
      if (revoke) setTimeout(function () { try { URL.revokeObjectURL(href); } catch (e) {} }, 4000);
    }
    function renderResult(r, fallbackName) {
      r = r || {};
      state.last = r;
      var saved = r.saved || null;
      var top = r.top || [];
      var marked = r.marked || (saved && saved.marked) || null;
      var strip = r.strip || (saved && saved.strip) || null;
      var name = (saved && saved.filename) || r.filename || fallbackName || 'upload';
      var width = r.width || (saved && saved.width) || null, height = r.height || (saved && saved.height) || null;
      var sizeBytes = (saved && saved.size_bytes) || r.size_bytes || null;
      var cands = (r.candidates != null) ? r.candidates : top.length;
      var elapsed = (r.elapsed_ms != null) ? r.elapsed_ms : (saved && saved.elapsed_ms);
      var paramsText = paramsSummary(r, saved);
      var key = (saved && saved.id) || state.curKey;
      var html = '';
      html += "<div class='up-res-head'><div><div class='up-res-title'>" + esc(name) + '</div><div class=\'up-res-meta\'>'
        + (width && height ? esc(width) + '&times;' + esc(height) + ' px &middot; ' : '')
        + (sizeBytes ? kb(sizeBytes) + ' &middot; ' : '')
        + esc(paramsText)
        + (saved && saved.uploaded_at ? ' &middot; saved in this browser ' + esc(when(saved.uploaded_at)) : ' &middot; just now')
        + '</div></div><div class=\'up-res-actions\'>';
      if (marked) html += "<button type='button' class='btn' data-up-dl='marked'>Download marked PNG</button>";
      if (strip) html += "<button type='button' class='btn' data-up-dl='strip'>Download strip</button>";
      html += "<button type='button' class='btn' data-up-dl='json'>Download JSON</button>";
      html += "<button type='button' class='btn' data-up-copy='1'>Copy JSON</button>";
      if (key) html += "<button type='button' class='btn up-btn-del' data-up-del='" + esc(key) + "'>Delete</button>";
      html += '</div></div>';
      html += "<div class='up-chips'>"
        + "<span class='up-chipstat'>candidates <b>" + esc(cands) + '</b></span>'
        + "<span class='up-chipstat'>top score <b>" + (top.length ? num(top[0].score) : '&mdash;') + '</b></span>'
        + "<span class='up-chipstat'>detector <b>" + esc(paramsText) + '</b></span>'
        + (elapsed != null ? "<span class='up-chipstat'>took <b>" + esc(elapsed) + ' ms</b></span>' : '')
        + "<span class='up-chipstat'>engine <b>browser detect &rarr; analyze</b></span>"
        + '</div>';
      if (r.message) html += "<div class='up-empty' style='text-align:left;padding:.1rem 0 .6rem'>" + esc(r.message) + '</div>';
      html += "<div class='up-res-grid'>"
        + "<div class='up-pane'><div class='up-pane-h'><span>DETECTION OVERLAY &mdash; top candidates boxed</span><i>click to zoom</i></div>"
        + (marked ? "<div class='up-imgwrap'><img src='" + marked + "' data-up-zoom='1' data-up-cap='" + esc(name + ' \u2014 detection overlay (' + cands + ' candidates)') + "' alt='Uploaded image with detected candidate boxes'></div>" : "<div class='up-empty'>no preview image</div>")
        + '</div>'
        + "<div class='up-pane'><div class='up-pane-h'><span>ENHANCEMENT STRIP &mdash; top candidate variants</span><i>stretch | residual | upscale</i></div>"
        + (strip ? "<div class='up-imgwrap'><img src='" + strip + "' data-up-zoom='1' data-up-cap='" + esc(name + ' \u2014 enhancement strip (top candidate)') + "' alt='Enhancement strip of the top candidate'></div>" : "<div class='up-empty'>no enhancement strip &mdash; " + (top.length ? 'not generated' : 'no candidates above threshold') + '</div>')
        + '</div></div>';
      html += "<div class='up-cands'><div class='up-cands-h'>TOP CANDIDATES</div>";
      html += top.length ? top.map(candHtml).join('') : "<div class='up-empty'>No candidates above threshold with these settings &mdash; try lowering z or switching method to annulus.</div>";
      html += '</div>';
      result.innerHTML = html;
      result.hidden = false;
      state.curKey = key || null;
    }

    function copyPayload() {
      var r = state.last || {}, slim = {};
      ['candidates', 'width', 'height', 'params', 'elapsed_ms', 'message', 'top', 'all_boxes'].forEach(function (k) { if (r[k] !== undefined) slim[k] = r[k]; });
      if (r.saved) slim.saved = { id: r.saved.id, filename: r.saved.filename, uploaded_at: r.saved.uploaded_at, width: r.saved.width, height: r.saved.height, size_bytes: r.saved.size_bytes, candidates: r.saved.candidates, params: r.saved.params, elapsed_ms: r.saved.elapsed_ms };
      return JSON.stringify(slim, null, 2);
    }
    function copyText(text, done) {
      function fallback() {
        try {
          var ta = document.createElement('textarea'); ta.value = text; ta.style.position = 'fixed'; ta.style.left = '-9999px';
          document.body.appendChild(ta); ta.select(); var ok = document.execCommand('copy'); document.body.removeChild(ta);
          if (ok) done(); else showError('Copy failed — use Download JSON instead.');
        } catch (e) { showError('Copy failed: ' + (e.message || e)); }
      }
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, fallback); else fallback();
    }

    /* history */
    function histCard(u) {
      var hasTop = u.top_score != null, cls = u.top_cls;
      var badgeCls = !hasTop ? 'up-pill' : (Number(cls) >= 2 ? 'up-pill up-pill-ok' : 'up-pill up-pill-bad');
      var n = Number(u.candidates) || 0, p = u.params || {};
      var pTxt = p.method ? (p.method + ' \u00b7 z ' + Number(p.z).toFixed(1)) : '';
      return "<div class='up-hcard' data-id='" + esc(u.id) + "' role='button' tabindex='0' aria-label='Open saved analysis of " + esc(u.filename) + "'>"
        + "<div class='up-hthumb'>" + (u.marked ? "<img loading='lazy' src='" + u.marked + "' alt=''>" : '') + '</div>'
        + "<div class='up-hbody'><div class='up-hname' title='" + esc(u.filename) + "'>" + esc(u.filename) + '</div>'
        + "<div class='up-hmeta'>" + esc(when(u.uploaded_at)) + ' &middot; ' + n + ' candidate' + (n === 1 ? '' : 's') + (hasTop ? ' &middot; top ' + num(u.top_score) : '') + '</div>'
        + "<div class='up-hrow'>"
        + (hasTop ? "<span class='" + badgeCls + "'>evidence class " + esc(cls) + '</span>' : "<span class='up-pill'>no candidates</span>")
        + (pTxt ? "<span class='up-hmeta' style='margin:0'>" + esc(pTxt) + '</span>' : '')
        + '</div></div>'
        + "<div class='up-htools'><button type='button' class='up-mini up-open' data-up-open='" + esc(u.id) + "'>Open</button>"
        + "<button type='button' class='up-mini up-delh' data-up-del='" + esc(u.id) + "' title='Delete upload' aria-label='Delete upload " + esc(u.filename) + "'>&#10005;</button></div></div>";
    }
    function allRecords() {
      if (!idbOk) return Promise.resolve(memStore.slice());
      return idbAll().catch(function () { idbOk = false; return memStore.slice(); });
    }
    function refreshHistory() {
      var q = (histQ.value || '').trim().toLowerCase(), sort = histSort.value || 'newest';
      return allRecords().then(function (records) {
        var ups = records.slice();
        if (q) ups = ups.filter(function (u) { return JSON.stringify(u).toLowerCase().indexOf(q) >= 0; });
        if (sort === 'oldest') ups.sort(function (a, b) { return (a.uploaded_at || '').localeCompare(b.uploaded_at || ''); });
        else if (sort === 'score') ups.sort(function (a, b) { return ((b.top_score != null ? b.top_score : -1) - (a.top_score != null ? a.top_score : -1)) || (b.uploaded_at || '').localeCompare(a.uploaded_at || ''); });
        else if (sort === 'candidates') ups.sort(function (a, b) { return ((b.candidates || 0) - (a.candidates || 0)) || (b.uploaded_at || '').localeCompare(a.uploaded_at || ''); });
        else if (sort === 'name') ups.sort(function (a, b) { return String(a.filename || '').toLowerCase().localeCompare(String(b.filename || '').toLowerCase()); });
        else ups.sort(function (a, b) { return (b.uploaded_at || '').localeCompare(a.uploaded_at || '') || String(b.id).localeCompare(String(a.id)); });
        var total = ups.length, shown = ups.slice(0, 24);
        histWrap.hidden = false;
        histCount.textContent = shown.length ? (total + ' saved' + (total > shown.length ? ' (showing ' + shown.length + ')' : '')) : '';
        histEl.innerHTML = shown.length ? shown.map(histCard).join('')
          : "<div class='ph'>" + (q ? 'No saved uploads match &ldquo;' + esc(q) + '&rdquo;.' : 'Nothing saved yet &mdash; analyzed images are kept in this browser.') + '</div>';
      }).catch(function () { histWrap.hidden = true; });
    }
    function openSaved(id) {
      if (!id) return;
      clearError();
      allRecords().then(function (records) {
        var rec = null;
        for (var i = 0; i < records.length; i++) if (String(records[i].id) === String(id)) { rec = records[i]; break; }
        if (!rec) { setStatus('error', 'PIPELINE // ERROR', 'Saved upload not found.'); return; }
        state.curKey = rec.id;
        renderResult({ candidates: rec.candidates, top: rec.top || [], all_boxes: rec.all_boxes || [], message: rec.message, width: rec.width, height: rec.height, params: rec.params, elapsed_ms: rec.elapsed_ms, marked: rec.marked, strip: rec.strip, saved: rec }, rec.filename);
        setStatus('done', 'PIPELINE // LOADED', 'Loaded saved analysis for ' + rec.filename + '.', paramsSummary(null, rec));
        if (result.scrollIntoView) { try { result.scrollIntoView({ behavior: 'smooth', block: 'nearest' }); } catch (e) {} }
      });
    }
    function deleteSaved(id, cardEl) {
      if (!id) return;
      if (window.confirm && !window.confirm('Delete this saved upload from this browser? This cannot be undone.')) return;
      var p = idbOk ? idbDelete(id).catch(function () { idbOk = false; }) : Promise.resolve();
      p.then(function () {
        memStore = memStore.filter(function (x) { return String(x.id) !== String(id); });
        if (String(state.curKey) === String(id)) {
          state.curKey = null; state.last = null; result.hidden = true; result.innerHTML = '';
          setStatus('idle', 'PIPELINE // IDLE', 'Upload deleted. Awaiting next intake.');
        }
        if (cardEl && cardEl.parentNode) cardEl.parentNode.removeChild(cardEl);
        refreshHistory();
      });
    }

    /* image decoding + per-file analysis */
    function decodeFile(file) {
      return new Promise(function (resolve, reject) {
        function fromSource(src, revoke) {
          var iw = src.width || src.naturalWidth, ih = src.height || src.naturalHeight;
          if (!iw || !ih) { reject(new Error('Could not read image dimensions')); return; }
          var maxPixels = 4000000, w = iw, h = ih;
          if (w * h > maxPixels) { var k = Math.sqrt(maxPixels / (w * h)); w = Math.max(8, Math.floor(w * k)); h = Math.max(8, Math.floor(h * k)); }
          var c = document.createElement('canvas'); c.width = w; c.height = h;
          var ctx = c.getContext('2d', { willReadFrequently: true });
          ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = 'high';
          ctx.drawImage(src, 0, 0, w, h);
          var data = ctx.getImageData(0, 0, w, h);
          if (revoke) { try { URL.revokeObjectURL(src.src); } catch (e) {} }
          resolve({ canvas: c, gray: PIPE.decodeGray(data), w: w, h: h, origW: iw, origH: ih });
        }
        if (window.createImageBitmap) {
          createImageBitmap(file).then(function (bmp) { fromSource(bmp, false); if (bmp.close) bmp.close(); }).catch(function () { fromImg(); });
        } else fromImg();
        function fromImg() {
          var url = URL.createObjectURL(file), img = new Image();
          img.onload = function () { fromSource(img, true); };
          img.onerror = function () { try { URL.revokeObjectURL(url); } catch (e) {} reject(new Error('Unsupported or corrupt image file - use PNG, JPG, WebP, TIFF, BMP or GIF')); };
          img.src = url;
        }
      });
    }

    function analyzeFile(file) {
      clearError();
      var name = file.name || 'pasted-image.png';
      var s = readSettings();
      var params = { z: s.z, method: s.method, scales: s.scales.slice(), min_size: s.minSize, rin: 5, rout: 15 };
      state.busy = true; state.current = name;
      drop.classList.remove('up-drag');
      fileInfo.hidden = false; fileInfo.textContent = name + ' \u00b7 ' + kb(file.size);
      showPreview(file);
      updateQueueLabel();
      setStatus('analyzing', 'PIPELINE // ANALYZING', 'Running in-browser detect \u2192 analyze on ' + name + ' (' + kb(file.size) + ')\u2026', settingsLabel(s));
      return new Promise(function (resolve) {
        // yield to the browser so the status paints before the synchronous detection starts
        setTimeout(function () {
          decodeFile(file).then(function (img) {
            var r = PIPE.analyze(img.gray, img.w, img.h, params, img.canvas);
            r.filename = name; r.size_bytes = file.size;
            r.orig_width = img.origW; r.orig_height = img.origH;
            var id = 's' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
            var rec = {
              id: id, filename: name, uploaded_at: new Date().toISOString(), size_bytes: file.size,
              width: img.origW, height: img.origH, candidates: r.candidates, top_score: r.top.length ? r.top[0].score : null,
              top_cls: r.top.length ? r.top[0].cls : null, top: r.top, all_boxes: r.all_boxes, message: r.message || null,
              params: r.params, elapsed_ms: r.elapsed_ms, marked: r.marked, strip: r.strip
            };
            r.saved = { id: id, filename: name, uploaded_at: rec.uploaded_at, width: rec.width, height: rec.height, size_bytes: rec.size_bytes, candidates: rec.candidates, params: rec.params, elapsed_ms: rec.elapsed_ms };
            var persist = idbOk ? idbPut(rec).catch(function () { idbOk = false; memStore.unshift(rec); }) : Promise.resolve(memStore.unshift(rec));
            return persist.then(function () {
              state.curKey = id;
              renderResult(r, name);
              var n = Number(r.candidates) || 0, el = (r.elapsed_ms != null ? ' \u00b7 ' + r.elapsed_ms + ' ms' : '');
              setStatus('done', 'PIPELINE // COMPLETE', n
                ? ('Analysis complete \u2014 ' + n + ' candidate' + (n === 1 ? '' : 's') + ' flagged in ' + name + '. Kept in My Uploads.')
                : ('Analysis complete \u2014 no candidates above threshold in ' + name + '. Kept in My Uploads.'),
                paramsSummary(r, null) + el);
              refreshHistory();
            });
          }).catch(function (e) {
            setStatus('error', 'PIPELINE // ERROR', 'Analysis failed for ' + name + '.');
            showError((e && e.message) ? e.message : String(e));
          }).then(function () {
            state.busy = false; state.current = null; fileIn.value = ''; updateQueueLabel(); resolve();
          });
        }, 30);
      });
    }

    function isImageFile(file) { return /^image\//i.test(file.type || '') || /\.(png|jpe?g|webp|tiff?|bmp|gif)$/i.test(file.name || ''); }
    function updateQueueLabel() {
      if (state.busy && state.current) { queueEl.hidden = false; queueEl.textContent = 'analyzing ' + state.current + (state.queue.length ? ' \u00b7 ' + state.queue.length + ' more queued' : ''); }
      else if (state.queue.length) { queueEl.hidden = false; queueEl.textContent = state.queue.length + ' queued'; }
      else { queueEl.hidden = true; queueEl.textContent = ''; }
    }
    function enqueueFiles(fileList) {
      var files = Array.prototype.slice.call(fileList || []);
      if (!files.length) return;
      clearError();
      var rejected = [];
      files.forEach(function (f) {
        if (!isImageFile(f)) { rejected.push((f.name || 'file') + ' (not an image)'); return; }
        if (f.size > MAX_BYTES) { rejected.push((f.name || 'file') + ' \u2014 ' + kb(f.size) + ' (over 30 MB)'); return; }
        if (f.size === 0) { rejected.push((f.name || 'file') + ' (empty)'); return; }
        state.queue.push(f);
      });
      if (rejected.length) { setStatus('error', 'PIPELINE // REJECTED', rejected.length + ' file(s) skipped.'); showError(rejected.join('; ')); }
      if (state.queue.length) pumpQueue();
    }
    function pumpQueue() {
      if (state.busy) return;
      var next = state.queue.shift();
      if (!next) { updateQueueLabel(); return; }
      analyzeFile(next).then(function () { pumpQueue(); });
    }

    /* events */
    drop.addEventListener('click', function (e) { if (e.target && e.target.closest && e.target.closest('input')) return; if (!state.busy) fileIn.click(); });
    drop.addEventListener('keydown', function (e) { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); if (!state.busy) fileIn.click(); } });
    fileIn.addEventListener('change', function () { if (fileIn.files && fileIn.files.length) enqueueFiles(fileIn.files); });
    ['dragenter', 'dragover'].forEach(function (ev) { drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.add('up-drag'); }); });
    ['dragleave', 'dragend'].forEach(function (ev) { drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.remove('up-drag'); }); });
    drop.addEventListener('drop', function (e) { e.preventDefault(); drop.classList.remove('up-drag'); var f = e.dataTransfer && e.dataTransfer.files; if (f && f.length) enqueueFiles(f); });
    window.addEventListener('dragover', function (e) { e.preventDefault(); });
    window.addEventListener('drop', function (e) { e.preventDefault(); });
    document.addEventListener('paste', function (e) {
      var t = e.target;
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
      var items = (e.clipboardData && e.clipboardData.items) || [], got = [];
      for (var i = 0; i < items.length; i++) if (items[i].type && items[i].type.indexOf('image/') === 0) { var f = items[i].getAsFile(); if (f) got.push(f); }
      if (got.length) enqueueFiles(got);
    });

    result.addEventListener('click', function (e) {
      var t = e.target; if (!t || !t.closest) return;
      var del = t.closest('[data-up-del]');
      if (del) { deleteSaved(del.getAttribute('data-up-del'), null); return; }
      var copy = t.closest('[data-up-copy]');
      if (copy) { copyText(copyPayload(), function () { copy.textContent = 'Copied \u2713'; clearTimeout(state.copyTimer); state.copyTimer = setTimeout(function () { copy.textContent = 'Copy JSON'; }, 1400); }); return; }
      var dl = t.closest('[data-up-dl]');
      if (dl) {
        var r = state.last || {}, nm = ((r.saved && r.saved.filename) || r.filename || 'upload').replace(/\.[^.]+$/, '');
        if (dl.getAttribute('data-up-dl') === 'marked' && r.marked) download(nm + '-marked.png', r.marked, false);
        else if (dl.getAttribute('data-up-dl') === 'strip' && r.strip) download(nm + '-strip.jpg', r.strip, false);
        else if (dl.getAttribute('data-up-dl') === 'json') download(nm + '-analysis.json', URL.createObjectURL(new Blob([copyPayload()], { type: 'application/json' })), true);
        return;
      }
      var zoom = t.closest('[data-up-zoom]');
      if (zoom) openLb(zoom.src, zoom.getAttribute('data-up-cap') || '');
    });
    histEl.addEventListener('click', function (e) {
      var t = e.target; if (!t || !t.closest) return;
      var del = t.closest('[data-up-del]');
      if (del && del.classList.contains('up-delh') || (del && del.closest('.up-hcard'))) { e.stopPropagation(); deleteSaved(del.getAttribute('data-up-del'), del.closest('.up-hcard')); return; }
      var card = t.closest('.up-hcard');
      if (card) openSaved(card.getAttribute('data-id'));
    });
    histEl.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      if (e.target && e.target.closest && e.target.closest('[data-up-del]')) return;
      var card = e.target && e.target.closest ? e.target.closest('.up-hcard') : null;
      if (card) { e.preventDefault(); openSaved(card.getAttribute('data-id')); }
    });
    histQ.addEventListener('input', function () { clearTimeout(state.histTimer); state.histTimer = setTimeout(refreshHistory, 220); });
    histSort.addEventListener('change', refreshHistory);

    refreshHistory();
    window.__nasaUploadLab = { mode: 'static', refreshHistory: refreshHistory };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
