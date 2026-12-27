'use strict';
/**
 * RelayAtlas StarGraphEngine — Refined Obsidian-grade force-directed constellation.
 *
 * Physics invariants:
 * - Repulsion, springs, and gentle anisotropic 16:9 containment gravity all stay in
 *   strict balance across cooling (alpha scales integration step, NEVER kills repulsion
 *   alone), so constellations remain wide, airy, and never collapse into a central clump.
 * - No artificial central hub black hole: topic constellations float organically across
 *   the full widescreen canvas, bridged by real Cross-AI / Cross-Machine relay filaments.
 * - Minimalist astronomical craft: crisp flat luminous star cores, hairline orbital
 *   reticles for top effort, delicate radar ripples for live activity, gossamer 0.75px
 *   constellation threads, and bare floating Obsidian typography (zero heavy boxes).
 */
window.RelayAtlasStarGraph = (function () {
  // Harmonious muted celestial palette (refined Obsidian/astronomy tones)
  const CELESTIAL_MAP = {
    '#2563eb': '#60a5fa',
    '#0d9488': '#2dd4bf',
    '#e11d48': '#f472b6',
    '#d97706': '#fbbf24',
    '#7c3aed': '#a78bfa',
    '#475569': '#94a3b8',
  };

  function refineTone(hex) {
    const low = String(hex || '').toLowerCase();
    return CELESTIAL_MAP[low] || hex || '#7dd3fc';
  }

  function hexToRgba(hex, alpha) {
    const h = String(hex || '#7dd3fc').replace('#', '');
    const full = h.length === 3 ? h.split('').map(c => c + c).join('') : h.padEnd(6, '0');
    const n = parseInt(full.slice(0, 6), 16);
    if (!Number.isFinite(n)) return `rgba(125,211,252,${alpha})`;
    return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})`;
  }

  function hashNum(str) {
    let h = 2166136261 >>> 0;
    const s = String(str || '');
    for (let i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619) >>> 0;
    }
    return (h % 10000) / 10000;
  }

  class Quad {
    constructor(cx, cy, half) {
      this.cx = cx; this.cy = cy; this.half = half;
      this.mass = 0; this.mx = 0; this.my = 0;
      this.body = null; this.kids = null;
    }
    insert(b) {
      if (this.mass === 0) {
        this.body = b; this.mass = b.mass; this.mx = b.x; this.my = b.y;
        return;
      }
      if (!this.kids) {
        const old = this.body;
        if (this.half < 1.5 || (Math.abs(old.x - b.x) < 0.05 && Math.abs(old.y - b.y) < 0.05)) {
          const tot = this.mass + b.mass;
          this.mx = (this.mx * this.mass + b.x * b.mass) / tot;
          this.my = (this.my * this.mass + b.y * b.mass) / tot;
          this.mass = tot;
          return;
        }
        this.body = null;
        const h = this.half * 0.5;
        this.kids = [
          new Quad(this.cx - h, this.cy - h, h),
          new Quad(this.cx + h, this.cy - h, h),
          new Quad(this.cx - h, this.cy + h, h),
          new Quad(this.cx + h, this.cy + h, h),
        ];
        this._place(old);
      }
      this._place(b);
      const tot = this.mass + b.mass;
      this.mx = (this.mx * this.mass + b.x * b.mass) / tot;
      this.my = (this.my * this.mass + b.y * b.mass) / tot;
      this.mass = tot;
    }
    _place(b) {
      const idx = (b.x >= this.cx ? 1 : 0) + (b.y >= this.cy ? 2 : 0);
      this.kids[idx].insert(b);
    }
    applyForce(b, strength, theta) {
      if (this.mass === 0 || this.body === b) return;
      let dx = b.x - this.mx;
      let dy = b.y - this.my;
      let d2 = dx * dx + dy * dy;
      if (d2 < 9) {
        const a = hashNum(b.id) * Math.PI * 2;
        dx = Math.cos(a) * 3; dy = Math.sin(a) * 3; d2 = 9;
      }
      const d = Math.sqrt(d2);
      if (!this.kids || (this.half * 2) / d < theta) {
        const minGap = b.r + (this.body ? this.body.r : 5) + 18;
        const soft = Math.max(d2, minGap * minGap * 0.45);
        const f = (strength * this.mass) / soft;
        b.fx += (dx / d) * f;
        b.fy += (dy / d) * f;
        return;
      }
      for (let i = 0; i < 4; i++) this.kids[i].applyForce(b, strength, theta);
    }
  }

  class StarGraphEngine {
    constructor(canvas, callbacks) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.cb = callbacks || {};
      this.nodes = [];
      this.nodeMap = new Map();
      this.edges = [];
      this.adj = new Map();
      this.bgStars = this._makeBgStars(220);
      this.cam = { x: 0, y: 0, scale: 0.9, tx: 0, ty: 0, tScale: 0.9, animating: false };
      this.alpha = 0;
      this.active = false;
      this.raf = 0;
      this.hovered = null;       // committed hover after dwell intent
      this.pointerNode = null;   // immediate node under cursor (cursor/ring only, no dim)
      this.hoverTimer = 0;
      this.leaveTimer = 0;
      this.focusNodeCache = null;
      this.focusBlend = 0;       // smooth 0..1 cinema fade for constellation focus
      this.selectedId = '';
      this.dragNode = null;
      this.panStart = null;
      this.moved = false;
      this.lastClickTime = 0;
      this.lastClickId = '';
      this.cutoffTs = Infinity;
      this.privacy = false;
      this.skin = 'galaxy';
      this.term = '';
      this.opts = {
        showSessions: true,
        showRelays: true,
        labelMode: 'auto', // 'auto' | 'all' | 'focus'
        repel: 920,
        gravity: 0.0042,
        linkDist: 1.0,
      };
      this._bindEvents();
      this._ro = new ResizeObserver(() => this._resize());
      this._ro.observe(canvas);
    }

    _makeBgStars(count) {
      const stars = [];
      let s = 429173;
      const rnd = () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; };
      const tints = ['#e2e8f0', '#cbd5e1', '#bae6fd', '#fde68a', '#ddd6fe'];
      for (let i = 0; i < count; i++) {
        stars.push({
          x: rnd(), y: rnd(),
          r: 0.45 + rnd() * 0.9,
          a: 0.10 + rnd() * 0.34,
          phase: rnd() * Math.PI * 2,
          speed: 0.35 + rnd() * 0.85,
          depth: 0.08 + rnd() * 0.16,
          color: tints[Math.floor(rnd() * tints.length)],
        });
      }
      return stars;
    }

    _resize() {
      const dpr = Math.min(window.devicePixelRatio || 1, 2.5);
      const w = Math.max(1, this.canvas.clientWidth);
      const h = Math.max(1, this.canvas.clientHeight);
      if (this.canvas.width !== Math.round(w * dpr) || this.canvas.height !== Math.round(h * dpr)) {
        this.canvas.width = Math.round(w * dpr);
        this.canvas.height = Math.round(h * dpr);
      }
      this.w = w; this.h = h; this.dpr = dpr;
    }

    setActive(on) {
      this.active = !!on;
      if (this.active) {
        this._resize();
        if (!this.raf) this._loop();
      } else if (this.raf) {
        cancelAnimationFrame(this.raf);
        this.raf = 0;
      }
    }

    setContext({ skin, privacy, term, selectedId, cutoffTs }) {
      if (skin !== undefined) this.skin = skin;
      if (privacy !== undefined) this.privacy = !!privacy;
      if (term !== undefined) this.term = String(term || '').toLowerCase();
      if (selectedId !== undefined) this.selectedId = selectedId || '';
      if (cutoffTs !== undefined) this.cutoffTs = cutoffTs;
    }

    setOption(key, val, rebuild = false) {
      this.opts[key] = val;
      if (rebuild && this._lastSnapshot) {
        this.setData(this._lastSnapshot, false);
      } else {
        this.reheat(0.65);
      }
    }

    reheat(amount = 0.85) {
      this.alpha = Math.max(this.alpha, amount);
    }

    reburst() {
      for (const n of this.nodes) {
        const ang = Math.atan2(n.y, n.x) + (Math.random() - 0.5) * 0.8;
        const boost = n.kind === 'domain' ? 16 : n.kind === 'cluster' ? 22 : 26;
        n.vx += Math.cos(ang) * boost;
        n.vy += Math.sin(ang) * boost;
      }
      this.reheat(1.0);
    }

    setData(snapshot, refit = true) {
      this._lastSnapshot = snapshot;
      const { domains, clusters, matches, relayEdges, maxTs } = snapshot;
      const oldPos = new Map();
      for (const n of this.nodes) oldPos.set(n.id, { x: n.x, y: n.y, vx: n.vx, vy: n.vy });

      const nodes = [];
      const edges = [];
      const nodeMap = new Map();
      const adj = new Map();
      const addNode = (obj) => {
        const prev = oldPos.get(obj.id);
        if (prev) { obj.x = prev.x; obj.y = prev.y; obj.vx = prev.vx * 0.25; obj.vy = prev.vy * 0.25; }
        obj.fx = 0; obj.fy = 0;
        nodes.push(obj);
        nodeMap.set(obj.id, obj);
        adj.set(obj.id, new Set());
      };
      const addEdge = (a, b, kind, color, weight = 1, label = '') => {
        if (!nodeMap.has(a) || !nodeMap.has(b) || a === b) return;
        edges.push({ src: nodeMap.get(a), dst: nodeMap.get(b), kind, color, weight, label });
        adj.get(a).add(b);
        adj.get(b).add(a);
      };

      const nowTs = Math.max(Date.now() / 1000, maxTs || 0);

      // 1. Seed Domain Constellation Anchors wide across a 16:9 cosmic ellipse (NO central black-hole node!)
      const dCount = Math.max(1, domains.length);
      const rx = dCount <= 3 ? 320 : 480;
      const ry = dCount <= 3 ? 190 : 270;
      domains.forEach((d, di) => {
        const ang = (di / dCount) * Math.PI * 2 - Math.PI * 0.72;
        const tone = refineTone(d.tone);
        addNode({
          id: d.id, kind: 'domain', label: d.title,
          color: tone, r: 7.0, mass: 3.6,
          x: Math.cos(ang) * rx, y: Math.sin(ang) * ry, vx: 0, vy: 0,
          ts: d.first === Infinity ? 0 : d.first,
          effortMin: 0, effortPct: 50, effortRank: 999, latestRank: 999,
          isLive: false, isDormant: false, hit: d.hit, ref: d,
        });
      });

      // 2. Project Cluster Stars fanned organically around each Domain sector
      const byDomain = new Map();
      for (const c of clusters) {
        const list = byDomain.get(c.parent.id) || [];
        list.push(c);
        byDomain.set(c.parent.id, list);
      }

      for (const [domId, cluList] of byDomain.entries()) {
        const domNode = nodeMap.get(domId);
        if (!domNode) continue;
        const baseAng = Math.atan2(domNode.y, domNode.x);
        const spread = Math.min(Math.PI * 1.45, Math.max(0.75, cluList.length * 0.42));
        cluList.forEach((c, ci) => {
          const frac = cluList.length === 1 ? 0 : (ci / (cluList.length - 1)) - 0.5;
          const jitter = (hashNum(c.id) - 0.5) * 0.25;
          const ang = baseAng + frac * spread + jitter;
          // Refined minimalist star radius hierarchy: 5.5px .. 15.5px
          const rad = 5.2 + Math.sqrt(Math.max(4, c.effortPct) / 100) * 10.5;
          const dist = 125 + rad * 3.2 + (ci % 3) * 48;
          const tone = refineTone(c.tone);
          addNode({
            id: c.id, kind: 'cluster', label: c.title,
            color: tone, r: rad, mass: 1.8 + (c.effortPct / 100) * 4.5,
            x: domNode.x + Math.cos(ang) * dist,
            y: domNode.y + Math.sin(ang) * dist,
            vx: 0, vy: 0,
            ts: c.first === Infinity ? 0 : c.first,
            latestTs: c.latestTs || 0,
            effortMin: c.effortMin || 0,
            effortPct: c.effortPct || 10,
            effortRank: c.effortRank || 999,
            latestRank: c.latestRank || 999,
            isLive: !!c.isLive,
            isDormant: !!c.isDormant,
            sessionCount: c.rows ? c.rows.length : 0,
            hit: c.hit, ref: c,
          });
          addEdge(domId, c.id, 'cluster', tone, c.isLive ? 1.3 : 1);
        });
      }

      // 3. Session Moons / Stardust — organic constellations (NOT stiff mechanical circles!)
      if (this.opts.showSessions && matches.length) {
        const MAX_SESSIONS = 320;
        const perClusterCap = clusters.length <= 12 ? 48 : clusters.length <= 26 ? 14 : 7;
        const picked = [];
        const pickedSet = new Set();

        for (const c of clusters) {
          const sorted = [...(c.rows || [])].sort((a, b) => (b.ts - a.ts));
          for (const s of sorted.slice(0, Math.min(perClusterCap, 6))) {
            if (!pickedSet.has(s.id) && picked.length < MAX_SESSIONS) {
              pickedSet.add(s.id); picked.push(s);
            }
          }
        }
        for (const s of matches) {
          if (picked.length >= MAX_SESSIONS) break;
          if (!pickedSet.has(s.id)) { pickedSet.add(s.id); picked.push(s); }
        }

        const prevByCluTool = new Map();
        const idxInClu = new Map();
        for (const s of picked) {
          const cluNode = nodeMap.get(s.cluster.id);
          if (!cluNode) continue;
          const k = idxInClu.get(cluNode.id) || 0;
          idxInClu.set(cluNode.id, k + 1);
          const h1 = hashNum(s.id), h2 = hashNum(s.id + ':r');
          const gAng = k * 2.3999632 + (h1 - 0.5) * 0.7;
          const dist = cluNode.r + 28 + Math.sqrt(k) * 14 + h2 * 34;
          const ageSec = s.ts ? Math.max(0, nowTs - s.ts) : 1e9;
          const eff = Number(s.raw.effortMin) || 3;
          const rad = 1.9 + Math.min(2.1, Math.sqrt(eff) * 0.18);
          addNode({
            id: s.id, kind: 'session', label: s.title,
            color: cluNode.color, r: rad, mass: 0.42,
            x: cluNode.x + Math.cos(gAng) * dist,
            y: cluNode.y + Math.sin(gAng) * dist,
            vx: 0, vy: 0,
            ts: s.ts || 0, latestTs: s.ts || 0,
            effortMin: eff, effortPct: 0, effortRank: 999, latestRank: 999,
            isLive: ageSec <= 7200, isDormant: ageSec > 14 * 86400,
            clusterId: cluNode.id, tool: s.tool, machine: s.machine,
            restOffset: 14 + h2 * 34,
            hit: s.hit, ref: s,
          });
          // Connect subagents to their parent session if present, else to cluster star
          const parentSess = s.parent && s.parent.depth >= 3 && nodeMap.has(s.parent.id) ? s.parent.id : cluNode.id;
          addEdge(parentSess, s.id, 'session', cluNode.color, 0.7);
          // Delicate organic filament linking consecutive same-tool sessions inside a cluster (Obsidian web feel!)
          const chainKey = `${cluNode.id}|${s.tool}`;
          const prevId = prevByCluTool.get(chainKey);
          if (prevId && k < 14 && (k % 3 === 1)) {
            addEdge(prevId, s.id, 'thread', cluNode.color, 0.35);
          }
          prevByCluTool.set(chainKey, s.id);
        }
      }

      // 4. Cross-AI Relays + Obsidian Shared-Concept Twin-Links between constellations
      const seenRelay = new Set();
      for (const re of (relayEdges || [])) {
        const srcId = nodeMap.has(re.srcCluster) ? re.srcCluster : re.src;
        const dstId = nodeMap.has(re.dstCluster) ? re.dstCluster : re.dst;
        if (!srcId || !dstId || srcId === dstId) continue;
        if (!nodeMap.has(srcId) || !nodeMap.has(dstId)) continue;
        const key = srcId < dstId ? `${srcId}|${dstId}` : `${dstId}|${srcId}`;
        if (seenRelay.has(key)) continue;
        seenRelay.add(key);
        const isConcept = re.bridgeType === 'concept';
        addEdge(srcId, dstId, isConcept ? 'concept' : 'relay', isConcept ? '#a78bfa' : '#fbbf24', 0.9, re.label || '跨 AI 接力');
      }

      this.nodes = nodes;
      this.nodeMap = nodeMap;
      this.edges = edges;
      this.adj = adj;
      this._clearHover(true);

      this.alpha = oldPos.size ? 0.55 : 0.95;
      const warmup = oldPos.size ? 30 : 110;
      if (this._skipSyncWarmup) {
        this._pendingWarmup = warmup;
        return;
      }
      for (let i = 0; i < warmup; i++) this._stepPhysics();
      this.alpha = Math.max(this.alpha, 0.18);

      if (refit) this.fit(true);
    }

    setDataAsync(snapshot, refit = true, onProgress = null) {
      return new Promise((resolve) => {
        this._skipSyncWarmup = true;
        this.setData(snapshot, false);
        this._skipSyncWarmup = false;
        const total = this._pendingWarmup || 110;
        const chunk = 28;
        let done = 0;
        const step = () => {
          const end = Math.min(total, done + chunk);
          while (done < end) { this._stepPhysics(); done++; }
          if (onProgress) onProgress(done / total);
          if (done < total) {
            requestAnimationFrame(step);
          } else {
            this.alpha = Math.max(this.alpha, 0.18);
            if (refit) this.fit(true);
            resolve();
          }
        };
        requestAnimationFrame(step);
      });
    }

    fit(instant = false) {
      if (!this.nodes.length) return;
      this._resize();
      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
      for (const n of this.nodes) {
        const pad = n.kind === 'cluster' ? n.r + 56 : n.r + 18;
        minX = Math.min(minX, n.x - pad);
        maxX = Math.max(maxX, n.x + pad);
        minY = Math.min(minY, n.y - pad);
        maxY = Math.max(maxY, n.y + pad);
      }
      const padX = 54, topPad = 76, botPad = 86;
      const usableW = Math.max(240, this.w - padX * 2);
      const usableH = Math.max(200, this.h - topPad - botPad);
      const spanW = Math.max(200, maxX - minX);
      const spanH = Math.max(160, maxY - minY);
      const s = Math.max(0.24, Math.min(1.55, usableW / spanW, usableH / spanH));
      const cx = (minX + maxX) / 2;
      const cy = (minY + maxY) / 2;
      const tx = this.w / 2 - cx * s;
      const ty = topPad + usableH / 2 - cy * s;
      if (instant) {
        this.cam.x = this.cam.tx = tx;
        this.cam.y = this.cam.ty = ty;
        this.cam.scale = this.cam.tScale = s;
        this.cam.animating = false;
      } else {
        this.cam.tx = tx; this.cam.ty = ty; this.cam.tScale = s; this.cam.animating = true;
      }
    }

    flyTo(nodeId, targetScale = 1.45) {
      const n = this.nodeMap.get(nodeId);
      if (!n) return false;
      this._resize();
      const s = Math.max(this.cam.scale, Math.min(2.2, targetScale));
      const drawerOffset = this.w > 700 ? 220 : 0;
      this.cam.tx = (this.w - drawerOffset) / 2 - n.x * s;
      this.cam.ty = this.h / 2 - n.y * s;
      this.cam.tScale = s;
      this.cam.animating = true;
      this.selectedId = nodeId;
      return true;
    }

    zoomBy(factor, px, py) {
      this.cam.animating = false;
      const cx = px ?? this.w / 2;
      const cy = py ?? this.h / 2;
      const next = Math.max(0.16, Math.min(4.8, this.cam.scale * factor));
      const ratio = next / this.cam.scale;
      this.cam.x = cx - (cx - this.cam.x) * ratio;
      this.cam.y = cy - (cy - this.cam.y) * ratio;
      this.cam.scale = next;
    }

    _toWorld(sx, sy) {
      return { x: (sx - this.cam.x) / this.cam.scale, y: (sy - this.cam.y) / this.cam.scale };
    }

    _hitTest(sx, sy) {
      const p = this._toWorld(sx, sy);
      const pad = 7 / Math.max(0.4, this.cam.scale);
      for (let i = this.nodes.length - 1; i >= 0; i--) {
        const n = this.nodes[i];
        if (n.ts && n.ts > this.cutoffTs) continue;
        const dx = p.x - n.x, dy = p.y - n.y;
        const rr = n.r + pad;
        if (dx * dx + dy * dy <= rr * rr) return n;
      }
      return null;
    }

    _stepPhysics() {
      if (this.alpha < 0.004 && !this.dragNode) return;
      const nodes = this.nodes;
      if (!nodes.length) return;

      // Zero force accumulators
      let minX = -300, maxX = 300, minY = -200, maxY = 200;
      for (const n of nodes) {
        n.fx = 0; n.fy = 0;
        if (n.x < minX) minX = n.x;
        if (n.x > maxX) maxX = n.x;
        if (n.y < minY) minY = n.y;
        if (n.y > maxY) maxY = n.y;
      }

      // 1. Barnes-Hut Many-Body Repulsion (FULL equilibrium strength — scaled uniformly by alpha at integration!)
      const half = Math.max(maxX - minX, maxY - minY) * 0.55 + 60;
      const qt = new Quad((minX + maxX) * 0.5, (minY + maxY) * 0.5, half);
      for (const n of nodes) qt.insert(n);

      const repel = this.opts.repel;
      const grav = this.opts.gravity;
      // Anisotropic 16:9 widescreen gravity: wider horizontally, tidier vertically!
      const gx = grav * 0.42;
      const gy = grav * 1.18;

      for (const n of nodes) {
        qt.applyForce(n, repel, 0.76);
        const gScale = n.kind === 'domain' ? 0.95 : n.kind === 'cluster' ? 0.52 : 0.14;
        n.fx -= n.x * gx * gScale;
        n.fy -= n.y * gy * gScale;
      }

      // 2. Pairwise collision breathing room between domains & project stars (prevents any star overlap!)
      const bigs = nodes.filter(n => n.kind !== 'session');
      for (let i = 0; i < bigs.length; i++) {
        const a = bigs[i];
        for (let j = i + 1; j < bigs.length; j++) {
          const b = bigs[j];
          const dx = b.x - a.x, dy = b.y - a.y;
          const d = Math.hypot(dx, dy) || 0.1;
          const minSep = a.r + b.r + (a.kind === 'domain' && b.kind === 'domain' ? 190 : 72);
          if (d < minSep) {
            const push = (minSep - d) * 0.085;
            const ux = dx / d, uy = dy / d;
            a.fx -= ux * push; a.fy -= uy * push;
            b.fx += ux * push; b.fy += uy * push;
          }
        }
      }

      // 3. Hooke Springs along edges (balanced at exact equilibrium with repulsion!)
      const distMult = this.opts.linkDist;
      for (const e of this.edges) {
        if ((e.kind === 'relay' || e.kind === 'concept') && !this.opts.showRelays) continue;
        const a = e.src, b = e.dst;
        const dx = b.x - a.x, dy = b.y - a.y;
        const d = Math.hypot(dx, dy) || 0.001;
        let rest, k;
        if (e.kind === 'cluster') { rest = (135 + b.r * 3.0) * distMult; k = 0.028; }
        else if (e.kind === 'session') { rest = (a.r + 32 + (b.restOffset || 18)) * distMult; k = 0.055; }
        else if (e.kind === 'thread') { rest = 34 * distMult; k = 0.014; }
        else { rest = 360 * distMult; k = 0.0022; } // relay & concept twin-links whisper-pull without collapsing!
        const f = (d - rest) * k;
        const fx = (dx / d) * f, fy = (dy / d) * f;
        const wa = 1 / (a.mass + 0.6), wb = 1 / (b.mass + 0.6), ws = wa + wb;
        a.fx += fx * (wa / ws); a.fy += fy * (wa / ws);
        b.fx -= fx * (wb / ws); b.fy -= fy * (wb / ws);
      }

      // 4. Uniform alpha-scaled velocity integration (keeps exact force ratio invariant as simulation cools!)
      const step = Math.min(1.0, 0.18 + this.alpha * 0.85);
      const damp = 0.78;
      for (const n of nodes) {
        if (n === this.dragNode) { n.vx = 0; n.vy = 0; continue; }
        n.vx = (n.vx + n.fx * step) * damp;
        n.vy = (n.vy + n.fy * step) * damp;
        const speed = Math.hypot(n.vx, n.vy);
        if (speed > 24) { n.vx = (n.vx / speed) * 24; n.vy = (n.vy / speed) * 24; }
        n.x += n.vx; n.y += n.vy;
      }
      this.alpha = this.dragNode ? Math.max(this.alpha * 0.985, 0.25) : this.alpha * 0.978;
    }

    _loop() {
      if (!this.active) { this.raf = 0; return; }
      this._stepPhysics();
      if (this.cam.animating) {
        this.cam.x += (this.cam.tx - this.cam.x) * 0.16;
        this.cam.y += (this.cam.ty - this.cam.y) * 0.16;
        this.cam.scale += (this.cam.tScale - this.cam.scale) * 0.16;
        if (Math.abs(this.cam.tx - this.cam.x) < 0.5 && Math.abs(this.cam.ty - this.cam.y) < 0.5 && Math.abs(this.cam.tScale - this.cam.scale) < 0.003) {
          this.cam.x = this.cam.tx; this.cam.y = this.cam.ty; this.cam.scale = this.cam.tScale;
          this.cam.animating = false;
        }
      }
      this._draw();
      this.raf = requestAnimationFrame(() => this._loop());
    }

    _clearHover(instant = false) {
      clearTimeout(this.hoverTimer); this.hoverTimer = 0;
      clearTimeout(this.leaveTimer); this.leaveTimer = 0;
      this.pointerNode = null;
      this.hovered = null;
      if (instant) { this.focusBlend = 0; this.focusNodeCache = null; }
    }

    _scheduleHover(hit) {
      if (hit === this.pointerNode) return;
      this.pointerNode = hit;
      clearTimeout(this.hoverTimer); this.hoverTimer = 0;
      clearTimeout(this.leaveTimer); this.leaveTimer = 0;
      if (hit) {
        // Require deliberate dwell (280ms on projects, 360ms on tiny session specks) before dimming cosmos
        const delay = this.hovered ? 140 : (hit.kind === 'session' ? 360 : 280);
        this.hoverTimer = setTimeout(() => {
          if (this.pointerNode === hit && !this.dragNode && !this.panStart) {
            this.hovered = hit;
          }
        }, delay);
      } else if (this.hovered) {
        // Brief grace period before smoothly releasing focus
        this.leaveTimer = setTimeout(() => {
          if (!this.pointerNode) this.hovered = null;
        }, 110);
      }
    }

    _draw() {
      const ctx = this.ctx, w = this.w, h = this.h, dpr = this.dpr;
      if (!ctx || !w || !h) return;
      const now = performance.now() / 1000;
      const light = this.skin === 'paper';
      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      // Smooth cinematic focus fade (zero jarring strobe when moving cursor!)
      const targetFocus = this.hovered || (this.selectedId ? this.nodeMap.get(this.selectedId) : null);
      if (targetFocus) {
        this.focusNodeCache = targetFocus;
        this.focusBlend += (1 - this.focusBlend) * 0.14;
        if (this.focusBlend > 0.995) this.focusBlend = 1;
      } else {
        this.focusBlend += (0 - this.focusBlend) * 0.11;
        if (this.focusBlend < 0.01) { this.focusBlend = 0; this.focusNodeCache = null; }
      }

      // 1. Refined Obsidian matte-midnight backdrop (crisp & understated — lets stars shine!)
      if (light) {
        ctx.fillStyle = '#F7F4EE';
        ctx.fillRect(0, 0, w, h);
      } else {
        const bg = ctx.createRadialGradient(w * 0.5, h * 0.48, 40, w * 0.5, h * 0.5, Math.max(w, h) * 0.85);
        bg.addColorStop(0, '#0e1322');
        bg.addColorStop(0.55, '#090c15');
        bg.addColorStop(1, '#05070d');
        ctx.fillStyle = bg;
        ctx.fillRect(0, 0, w, h);

        // Whisper-subtle deep starlight dust (low alpha, razor crisp)
        for (const st of this.bgStars) {
          const sx = ((st.x * w + this.cam.x * st.depth * 0.22) % w + w) % w;
          const sy = ((st.y * h + this.cam.y * st.depth * 0.22) % h + h) % h;
          const tw = 0.72 + 0.28 * Math.sin(now * st.speed + st.phase);
          ctx.globalAlpha = st.a * tw;
          ctx.fillStyle = st.color;
          ctx.beginPath();
          ctx.arc(sx, sy, st.r, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.globalAlpha = 1;
      }

      // Focus neighborhood using smoothed focusBlend (0 = calm cosmos, 1 = focused constellation)
      const focusNode = this.focusBlend > 0.01 ? this.focusNodeCache : null;
      const fb = this.focusBlend;
      let focusSet = null;
      if (focusNode && this.nodeMap.has(focusNode.id)) {
        focusSet = new Set([focusNode.id]);
        const nb = this.adj.get(focusNode.id);
        if (nb) for (const id of nb) focusSet.add(id);
        if (focusNode.kind === 'session' && focusNode.clusterId) {
          focusSet.add(focusNode.clusterId);
          const cnb = this.adj.get(focusNode.clusterId);
          if (cnb) for (const id of cnb) focusSet.add(id);
        }
      }

      const vis = (n) => !n.ts || n.ts <= this.cutoffTs;

      ctx.translate(this.cam.x, this.cam.y);
      ctx.scale(this.cam.scale, this.cam.scale);

      const invZoom = 1 / Math.max(0.55, Math.sqrt(this.cam.scale));

      // 2. Hairline Obsidian Constellation Filaments + Cross-Project Twin-Links
      const focusEdgeLabels = [];
      for (const e of this.edges) {
        if ((e.kind === 'relay' || e.kind === 'concept') && !this.opts.showRelays) continue;
        if (!vis(e.src) || !vis(e.dst)) continue;
        const inFocus = !focusSet || (focusSet.has(e.src.id) && focusSet.has(e.dst.id));
        const isHot = e.dst.kind === 'cluster' && e.dst.isLive;

        ctx.save();
        if (e.kind === 'relay' || e.kind === 'concept') {
          const isConcept = e.kind === 'concept';
          ctx.setLineDash(isConcept ? [2.5, 4] : [4, 5]);
          if (!isConcept) ctx.lineDashOffset = -now * 10;
          const restA = light ? 0.30 : (isConcept ? 0.22 : 0.26);
          const targetA = inFocus ? (isConcept ? 0.65 : 0.75) : 0.04;
          const a = restA + (targetA - restA) * fb;
          ctx.strokeStyle = hexToRgba(isConcept ? '#a78bfa' : '#fbbf24', a);
          ctx.lineWidth = (0.85 + (inFocus ? 0.45 : 0) * fb) * invZoom;
          const curveBias = isConcept ? -0.10 : 0.12;
          const mx = (e.src.x + e.dst.x) * 0.5 - (e.dst.y - e.src.y) * curveBias;
          const my = (e.src.y + e.dst.y) * 0.5 + (e.dst.x - e.src.x) * curveBias;
          ctx.beginPath();
          ctx.moveTo(e.src.x, e.src.y);
          ctx.quadraticCurveTo(mx, my, e.dst.x, e.dst.y);
          ctx.stroke();
          if (focusSet && inFocus && fb > 0.45 && e.label && !this.privacy && focusEdgeLabels.length < 4) {
            // Quadratic Bezier midpoint at t=0.5
            const bx = 0.25 * e.src.x + 0.5 * mx + 0.25 * e.dst.x;
            const by = 0.25 * e.src.y + 0.5 * my + 0.25 * e.dst.y;
            focusEdgeLabels.push({ x: bx, y: by, text: e.label, color: isConcept ? '#c4b5fd' : '#fde68a' });
          }
        } else {
          const restAlpha = e.kind === 'cluster' ? (isHot ? 0.42 : 0.20) : e.kind === 'thread' ? 0.11 : 0.16;
          const focusAlpha = inFocus ? Math.min(0.80, restAlpha * 2.6) : (light ? 0.055 : 0.045);
          const alpha = restAlpha + (focusAlpha - restAlpha) * fb;
          const col = isHot && inFocus ? '#34d399' : (light ? '#64748b' : (fb > 0.35 && inFocus ? e.color : '#8da5cb'));
          ctx.strokeStyle = hexToRgba(col, alpha);
          ctx.lineWidth = ((isHot ? 1.05 : 0.72) + (inFocus ? 0.42 : 0) * fb) * invZoom;
          ctx.beginPath();
          ctx.moveTo(e.src.x, e.src.y);
          ctx.lineTo(e.dst.x, e.dst.y);
          ctx.stroke();

          // Delicate travelling photon pulse along live active project edges
          if (isHot && inFocus && !light) {
            const p = (now * 0.45 + hashNum(e.dst.id)) % 1;
            const px = e.src.x + (e.dst.x - e.src.x) * p;
            const py = e.src.y + (e.dst.y - e.src.y) * p;
            ctx.fillStyle = 'rgba(167,243,208,0.85)';
            ctx.beginPath();
            ctx.arc(px, py, 1.7 * invZoom, 0, Math.PI * 2);
            ctx.fill();
          }
        }
        ctx.restore();
      }

      // 3. Refined Minimalist Vector Star Nodes (FLAT luminous cores, zero 3D billiard marbles!)
      for (const n of this.nodes) {
        if (!vis(n)) continue;
        const inFocus = !focusSet || focusSet.has(n.id);
        const searchDim = this.term && !n.hit;
        const restAlpha = searchDim ? 0.14 : (n.isDormant ? 0.55 : 1.0);
        const focusAlpha = (!inFocus || searchDim) ? 0.18 : 1.0;
        const dimAlpha = restAlpha + (focusAlpha - restAlpha) * fb;
        const isHeavy = n.kind === 'cluster' && n.effortRank === 1;
        const isLive = n.kind === 'cluster' && n.isLive;
        const isSel = n.id === this.selectedId || n === this.hovered;
        const isAim = n === this.pointerNode && !isSel;

        ctx.save();
        ctx.globalAlpha = dimAlpha;

        // Delicate 1px astrolabe radar ripple for "最新在搞"
        if (isLive && inFocus) {
          const phase = (now * 0.48 + (n.latestRank || 1) * 0.25) % 1;
          const pr = n.r + 3 + phase * (n.r * 1.4 + 14);
          ctx.strokeStyle = hexToRgba('#34d399', (1 - phase) * 0.65);
          ctx.lineWidth = 1.05 * invZoom;
          ctx.beginPath();
          ctx.arc(n.x, n.y, pr, 0, Math.PI * 2);
          ctx.stroke();
        }

        // Whisper-soft atmospheric star glow (never muddy!)
        if (!light && (n.kind !== 'session' || isSel || n.isLive)) {
          const glowCol = isHeavy ? '#fbbf24' : isLive ? '#34d399' : n.color;
          const gr = n.r * (isHeavy ? 3.1 : isLive ? 2.8 : 2.3);
          const halo = ctx.createRadialGradient(n.x, n.y, n.r * 0.35, n.x, n.y, gr);
          halo.addColorStop(0, hexToRgba(glowCol, isHeavy ? 0.32 : isLive ? 0.28 : 0.18));
          halo.addColorStop(1, 'rgba(0,0,0,0)');
          ctx.fillStyle = halo;
          ctx.beginPath();
          ctx.arc(n.x, n.y, gr, 0, Math.PI * 2);
          ctx.fill();
        }

        // Minimalist golden astrolabe double-reticle for #1 "花时间最多"
        if (isHeavy) {
          ctx.strokeStyle = light ? 'rgba(180,83,9,0.75)' : 'rgba(253,224,71,0.72)';
          ctx.lineWidth = 1.0 * invZoom;
          ctx.beginPath();
          ctx.arc(n.x, n.y, n.r + 4.5 * invZoom, 0, Math.PI * 2);
          ctx.stroke();

          ctx.save();
          ctx.setLineDash([2.5, 4]);
          ctx.strokeStyle = light ? 'rgba(180,83,9,0.45)' : 'rgba(253,224,71,0.38)';
          ctx.lineWidth = 0.85 * invZoom;
          ctx.beginPath();
          ctx.arc(n.x, n.y, n.r + 9.5 * invZoom, 0, Math.PI * 2);
          ctx.stroke();
          ctx.restore();
        }

        // Crisp flat star body (Obsidian minimalist precision!)
        const fillCol = isHeavy ? '#fbbf24' : n.kind === 'session' && n.isLive ? '#34d399' : n.color;
        ctx.fillStyle = fillCol;
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
        ctx.fill();

        // Bright pinpoint star core + crisp subtle rim on Domain & Project stars
        if (n.kind !== 'session') {
          ctx.fillStyle = light ? 'rgba(255,255,255,0.45)' : 'rgba(255,255,255,0.68)';
          ctx.beginPath();
          ctx.arc(n.x, n.y, Math.max(1.5, n.r * 0.28), 0, Math.PI * 2);
          ctx.fill();

          ctx.strokeStyle = isLive
            ? (light ? '#059669' : '#6ee7b7')
            : isHeavy
              ? (light ? '#b45309' : '#fef08a')
              : (light ? 'rgba(255,255,255,0.8)' : 'rgba(255,255,255,0.28)');
          ctx.lineWidth = (isLive || isHeavy ? 1.3 : 0.8) * invZoom;
          ctx.beginPath();
          ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
          ctx.stroke();
        }

        // Crisp white selection / hover reticle (whisper-subtle ring when merely passing over)
        if (isSel) {
          ctx.strokeStyle = light ? '#1d4ed8' : '#f8fafc';
          ctx.lineWidth = 1.6 * invZoom;
          ctx.beginPath();
          ctx.arc(n.x, n.y, n.r + 4 * invZoom, 0, Math.PI * 2);
          ctx.stroke();
        } else if (isAim) {
          ctx.strokeStyle = light ? 'rgba(29,78,216,0.45)' : 'rgba(226,236,255,0.48)';
          ctx.lineWidth = 1.0 * invZoom;
          ctx.beginPath();
          ctx.arc(n.x, n.y, n.r + 3 * invZoom, 0, Math.PI * 2);
          ctx.stroke();
        }

        ctx.restore();
      }

      // 4. Bare Floating Obsidian Typography (ZERO heavy pill boxes!)
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      // Render illuminated cross-project twin-link & relay reason whisper labels on hover/focus
      for (const fl of focusEdgeLabels) {
        const fx = fl.x * this.cam.scale + this.cam.x;
        const fy = fl.y * this.cam.scale + this.cam.y;
        ctx.save();
        ctx.globalAlpha = Math.min(1, (fb - 0.35) * 1.6);
        ctx.font = `500 9.5px 'Microsoft YaHei UI','PingFang SC',system-ui,sans-serif`;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.strokeStyle = light ? 'rgba(247,244,238,0.92)' : 'rgba(7,10,18,0.94)';
        ctx.lineWidth = 3;
        ctx.strokeText(fl.text, fx, fy);
        ctx.fillStyle = light ? '#6d28d9' : fl.color;
        ctx.fillText(fl.text, fx, fy);
        ctx.restore();
      }
      const placed = [];
      const overlaps = (box) => {
        for (const o of placed) {
          if (!(box.r < o.l || box.l > o.r || box.b < o.t || box.t > o.b)) return true;
        }
        return false;
      };

      const labelCandidates = [];
      const strongFocus = focusSet && fb > 0.35;
      for (const n of this.nodes) {
        if (!vis(n)) continue;
        const inFocus = !strongFocus || focusSet.has(n.id);
        if (!inFocus && n !== this.hovered && n.id !== this.selectedId) continue;
        let pri = 0;
        if (n === this.hovered || n.id === this.selectedId) pri = 1000;
        else if (n.kind === 'cluster' && (n.effortRank === 1 || n.latestRank === 1)) pri = 900;
        else if (n.kind === 'cluster' && n.isLive) pri = 780 + n.effortPct;
        else if (n.kind === 'cluster') pri = 420 + n.effortPct;
        else if (n.kind === 'domain') pri = 310;
        else if (n.kind === 'session' && (this.cam.scale >= 1.35 || strongFocus)) pri = 120 + (n.isLive ? 40 : 0);
        else continue;

        if (this.opts.labelMode === 'focus' && pri < 780) continue;
        labelCandidates.push({ n, pri });
      }
      labelCandidates.sort((a, b) => b.pri - a.pri);

      const fmtEffort = this.cb.fmtEffort || ((m) => `${Math.round(m)}m`);
      const fmtAgo = this.cb.fmtAgo || (() => '');

      for (const { n, pri } of labelCandidates) {
        const sx = n.x * this.cam.scale + this.cam.x;
        const sy = n.y * this.cam.scale + this.cam.y;
        const sr = n.r * this.cam.scale;
        if (sx < -140 || sx > w + 140 || sy < -50 || sy > h + 50) continue;

        const forceShow = pri >= 900 || this.opts.labelMode === 'all';
        if (!forceShow && n.kind === 'cluster' && this.cam.scale < 0.36 && n.effortRank > 10) continue;

        let text = this.privacy && n.kind !== 'domain' ? '已隐藏' : n.label;
        if (text.length > 16 && n !== this.hovered) text = text.slice(0, 15) + '…';

        let sub = '';
        if (n.kind === 'cluster' && (pri >= 900 || n === this.hovered || this.cam.scale >= 0.85)) {
          const parts = [];
          if (n.effortRank === 1) parts.push('最耗时');
          if (n.latestRank === 1) parts.push('最新');
          parts.push(fmtEffort(n.effortMin));
          const ago = fmtAgo(n.latestTs);
          if (ago) parts.push(ago);
          sub = parts.join(' · ');
        } else if (n.kind === 'session' && n === this.hovered) {
          sub = `${n.machine || ''} · ${fmtEffort(n.effortMin)} · ${fmtAgo(n.ts)}`;
        }

        const isHero = pri >= 900 || n === this.hovered;
        const fontSize = n.kind === 'domain' ? 10.5 : n.kind === 'cluster' ? (isHero ? 12 : 11) : 10;
        const weight = isHero ? '600' : '500';
        ctx.font = `${weight} ${fontSize}px 'Microsoft YaHei UI','PingFang SC',system-ui,sans-serif`;
        const tw = ctx.measureText(text).width;
        let sw = 0;
        if (sub) {
          ctx.font = `500 9.5px 'Microsoft YaHei UI','PingFang SC',system-ui,sans-serif`;
          sw = ctx.measureText(sub).width;
        }
        const bw = Math.max(tw, sw) + 8;
        const bh = sub ? 27 : 15;
        const ty = sy + sr + (n.kind === 'cluster' && n.effortRank === 1 ? 11 : 7);
        const box = { l: sx - bw / 2, r: sx + bw / 2, t: ty - 2, b: ty + bh + 2 };

        if (!forceShow && overlaps(box)) continue;
        placed.push(box);

        ctx.save();
        ctx.textAlign = 'center';
        ctx.textBaseline = 'top';
        ctx.lineJoin = 'round';

        // Crisp dark halo stroke behind bare floating typography (signature Obsidian legibility without boxes!)
        ctx.font = `${weight} ${fontSize}px 'Microsoft YaHei UI','PingFang SC',system-ui,sans-serif`;
        ctx.strokeStyle = light ? 'rgba(247,244,238,0.92)' : 'rgba(7,10,18,0.92)';
        ctx.lineWidth = 3.2;
        ctx.strokeText(text, sx, ty);

        const isHeavy = n.kind === 'cluster' && n.effortRank === 1;
        const isLive = n.kind === 'cluster' && n.latestRank === 1;
        ctx.fillStyle = light
          ? (n.kind === 'domain' ? '#64748b' : '#1e293b')
          : (n.kind === 'domain' ? hexToRgba(n.color, 0.85) : isHeavy ? '#fde68a' : isLive ? '#a7f3d0' : (isHero ? '#f8fafc' : 'rgba(226,236,255,0.82)'));
        ctx.fillText(text, sx, ty);

        if (sub) {
          ctx.font = `500 9.5px 'Microsoft YaHei UI','PingFang SC',system-ui,sans-serif`;
          ctx.lineWidth = 2.6;
          ctx.strokeText(sub, sx, ty + fontSize + 2.5);
          ctx.fillStyle = light
            ? '#64748b'
            : (isHeavy ? 'rgba(252,211,77,0.86)' : isLive ? 'rgba(110,231,183,0.88)' : 'rgba(148,168,200,0.78)');
          ctx.fillText(sub, sx, ty + fontSize + 2.5);
        }
        ctx.restore();
      }

      ctx.restore();
    }

    _bindEvents() {
      const c = this.canvas;
      const pos = (ev) => {
        const r = c.getBoundingClientRect();
        return { x: ev.clientX - r.left, y: ev.clientY - r.top };
      };

      c.addEventListener('wheel', (ev) => {
        ev.preventDefault();
        const p = pos(ev);
        const factor = Math.exp(-ev.deltaY * (ev.deltaMode ? 0.045 : 0.0016));
        this.zoomBy(factor, p.x, p.y);
      }, { passive: false });

      c.addEventListener('pointerdown', (ev) => {
        if (ev.button !== 0) return;
        c.setPointerCapture(ev.pointerId);
        const p = pos(ev);
        this.moved = false;
        this.cam.animating = false;
        const hit = this._hitTest(p.x, p.y);
        if (hit) {
          clearTimeout(this.hoverTimer); this.hoverTimer = 0;
          this.dragNode = hit;
          this.panStart = { x: p.x, y: p.y };
          this.reheat(0.4);
        } else {
          this._clearHover(false);
          this.dragNode = null;
          this.panStart = { x: p.x, y: p.y, cx: this.cam.x, cy: this.cam.y };
        }
      });

      c.addEventListener('pointermove', (ev) => {
        const p = pos(ev);
        if (this.dragNode) {
          if (Math.hypot(p.x - this.panStart.x, p.y - this.panStart.y) > 3) this.moved = true;
          const w = this._toWorld(p.x, p.y);
          this.dragNode.x = w.x;
          this.dragNode.y = w.y;
          this.dragNode.vx = 0; this.dragNode.vy = 0;
          return;
        }
        if (this.panStart) {
          const dx = p.x - this.panStart.x, dy = p.y - this.panStart.y;
          if (Math.hypot(dx, dy) > 3) this.moved = true;
          this.cam.x = this.panStart.cx + dx;
          this.cam.y = this.panStart.cy + dy;
          return;
        }
        const hit = this._hitTest(p.x, p.y);
        this._scheduleHover(hit);
        c.style.cursor = hit ? 'pointer' : 'grab';
      });

      const endPointer = () => {
        if (!this.panStart && !this.dragNode) return;
        const clicked = this.dragNode;
        const wasMoved = this.moved;
        this.dragNode = null;
        this.panStart = null;
        if (!wasMoved) {
          if (clicked) {
            const now = Date.now();
            const isDbl = clicked.id === this.lastClickId && now - this.lastClickTime < 340;
            this.lastClickId = clicked.id;
            this.lastClickTime = now;
            if (isDbl && clicked.kind === 'cluster') {
              this.flyTo(clicked.id, 1.85);
            }
            if (this.cb.onSelect) this.cb.onSelect(clicked.id, clicked.kind);
          } else if (this.cb.onClear) {
            this.cb.onClear();
          }
        }
      };
      c.addEventListener('pointerup', endPointer);
      c.addEventListener('pointercancel', endPointer);
      c.addEventListener('pointerleave', () => {
        if (!this.dragNode && !this.panStart) this._clearHover(false);
      });
    }
  }

  return { StarGraphEngine };
})();
