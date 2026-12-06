// Scanned-looking wireframe models of the hardware PhysicalOS knows, drawn on 2D canvases.
// No WebGL and no library: each model is a few hundred line segments, projected and stroked in two
// passes (near edges bright, far edges dim). One requestAnimationFrame loop drives every canvas.
(() => {
    // ---------- geometry ----------
    // A model is a list of segments [x1, y1, z1, x2, y2, z2] in a box about 2 units tall, y up.
    const TAU = Math.PI * 2;
    function mat(m = null) { return m ? m.slice() : [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]; } // 3x3 rotation + translation
    const apply = (m, [x, y, z]) => [m[0] * x + m[1] * y + m[2] * z + m[9], m[3] * x + m[4] * y + m[5] * z + m[10], m[6] * x + m[7] * y + m[8] * z + m[11]];
    function mul(a, b) { // a then b's local frame: a * b
        const r = mat();
        for (let i = 0; i < 3; i++) for (let j = 0; j < 3; j++) r[i * 3 + j] = a[i * 3] * b[j] + a[i * 3 + 1] * b[3 + j] + a[i * 3 + 2] * b[6 + j];
        const t = apply(a, [b[9], b[10], b[11]]);
        r[9] = t[0]; r[10] = t[1]; r[11] = t[2];
        return r;
    }
    const move = (x, y, z) => { const m = mat(); m[9] = x; m[10] = y; m[11] = z; return m; };
    const rotX = a => { const c = Math.cos(a), s = Math.sin(a); return [1, 0, 0, 0, c, -s, 0, s, c, 0, 0, 0]; };
    const rotY = a => { const c = Math.cos(a), s = Math.sin(a); return [c, 0, s, 0, 1, 0, -s, 0, c, 0, 0, 0]; };
    const rotZ = a => { const c = Math.cos(a), s = Math.sin(a); return [c, -s, 0, s, c, 0, 0, 0, 1, 0, 0, 0]; };

    class Builder {
        constructor() { this.segs = []; this.m = mat(); this.stack = []; }
        push(m) { this.stack.push(this.m); this.m = mul(this.m, m); return this; }
        pop() { this.m = this.stack.pop(); return this; }
        line(a, b) { const p = apply(this.m, a), q = apply(this.m, b); this.segs.push([...p, ...q]); return this; }
        poly(points, closed = true) { for (let i = 0; i < points.length - (closed ? 0 : 1); i++) this.line(points[i], points[(i + 1) % points.length]); return this; }
        // Box centred at (x, y, z), with an extra mid-line on each face for a scanned mesh look.
        box(x, y, z, w, h, d, grid = 1) {
            const X = [x - w / 2, x + w / 2], Y = [y - h / 2, y + h / 2], Z = [z - d / 2, z + d / 2];
            for (const yy of Y) for (const zz of Z) this.line([X[0], yy, zz], [X[1], yy, zz]);
            for (const xx of X) for (const zz of Z) this.line([xx, Y[0], zz], [xx, Y[1], zz]);
            for (const xx of X) for (const yy of Y) this.line([xx, yy, Z[0]], [xx, yy, Z[1]]);
            for (let i = 1; i < grid; i++) {
                const f = i / grid;
                const yy = Y[0] + h * f;
                this.poly([[X[0], yy, Z[0]], [X[1], yy, Z[0]], [X[1], yy, Z[1]], [X[0], yy, Z[1]]]);
            }
            return this;
        }
        // Cylinder along local y, centred at (x, y, z).
        cyl(x, y, z, r, h, n = 16, rings = 2, spokes = true) {
            const ring = yy => Array.from({ length: n }, (_, i) => [x + r * Math.cos(i / n * TAU), yy, z + r * Math.sin(i / n * TAU)]);
            for (let k = 0; k < rings; k++) this.poly(ring(y - h / 2 + h * k / Math.max(1, rings - 1)));
            if (spokes) for (let i = 0; i < n; i += 2) {
                const a = i / n * TAU;
                this.line([x + r * Math.cos(a), y - h / 2, z + r * Math.sin(a)], [x + r * Math.cos(a), y + h / 2, z + r * Math.sin(a)]);
            }
            return this;
        }
        // Truncated cone along local y.
        cone(x, y, z, r1, r2, h, n = 18) {
            const ring = (yy, r) => Array.from({ length: n }, (_, i) => [x + r * Math.cos(i / n * TAU), yy, z + r * Math.sin(i / n * TAU)]);
            const a = ring(y - h / 2, r1), b = ring(y + h / 2, r2);
            this.poly(a); this.poly(b);
            for (let i = 0; i < n; i += 2) this.line(a[i], b[i]);
            return this;
        }
        disc(x, y, z, r, n = 16) { return this.poly(Array.from({ length: n }, (_, i) => [x + r * Math.cos(i / n * TAU), y, z + r * Math.sin(i / n * TAU)])); }
    }

    const MODELS = {
        camera() {
            const b = new Builder();
            b.box(0, 0, 0, 1.25, 1.25, 1.1, 3);
            b.push(rotX(Math.PI / 2)).cyl(0, 0.62, 0, 0.38, 0.22, 20, 2).cyl(0, 0.75, 0, 0.26, 0.06, 20, 1, false).cyl(0, 0.76, 0, 0.13, 0.02, 14, 1, false).pop();
            b.box(0.42, 0.48, 0.56, 0.12, 0.08, 0.02);
            b.box(0, -0.72, 0, 0.5, 0.2, 0.5);
            return b.segs;
        },
        stick() {
            const b = new Builder();
            b.push(rotZ(-0.12));
            b.box(0, 0, 0, 0.62, 1.9, 0.32, 6);
            b.poly([[-0.22, 0.75, 0.165], [0.22, 0.75, 0.165], [0.22, 0.05, 0.165], [-0.22, 0.05, 0.165]]);
            b.poly([[-0.18, 0.7, 0.17], [0.18, 0.7, 0.17], [0.18, 0.1, 0.17], [-0.18, 0.1, 0.17]]);
            b.push(rotX(Math.PI / 2)).cyl(0, 0.17, 0.35, 0.13, 0.04, 14, 2).pop();
            b.box(0.33, 0.45, 0, 0.04, 0.3, 0.12);
            b.box(0, -0.98, 0, 0.18, 0.06, 0.1);
            return b.segs;
        },
        arm(joints = []) {
            const j = i => (Number.isFinite(joints[i]) ? joints[i] : [0, 0.5, -1.1, 0, 0.6, 0][i]);
            const b = new Builder();
            b.push(move(0, -1, 0));
            b.cyl(0, 0.08, 0, 0.5, 0.16, 20, 2).cyl(0, 0.2, 0, 0.32, 0.1, 16, 2);
            b.push(mul(move(0, 0.28, 0), rotY(j(0))));
            b.box(0, 0.14, 0, 0.42, 0.28, 0.36, 2);
            b.push(mul(move(0, 0.3, 0), rotZ(-j(1))));
            b.push(rotX(Math.PI / 2)).cyl(0, 0, 0, 0.14, 0.42, 12, 2).pop();
            b.box(0, 0.42, 0, 0.16, 0.84, 0.2, 3);
            b.push(mul(move(0, 0.84, 0), rotZ(-j(2))));
            b.push(rotX(Math.PI / 2)).cyl(0, 0, 0, 0.11, 0.34, 12, 2).pop();
            b.box(0.34, 0, 0, 0.7, 0.13, 0.16, 3);
            b.push(mul(move(0.7, 0, 0), rotX(j(3))));
            b.push(rotX(Math.PI / 2)).cyl(0, 0, 0, 0.09, 0.26, 12, 2).pop();
            b.push(rotZ(-j(4)));
            b.box(0.14, 0, 0, 0.22, 0.12, 0.14);
            b.push(mul(move(0.27, 0, 0), rotX(j(5))));
            b.box(0.02, 0, 0, 0.06, 0.24, 0.2);
            b.box(0.16, 0.08, 0, 0.24, 0.04, 0.08);
            b.box(0.16, -0.08, 0, 0.24, 0.04, 0.08);
            return b.segs;
        },
        lamp() {
            const b = new Builder();
            b.push(move(0, -1, 0));
            b.cyl(0, 0.09, 0, 0.62, 0.18, 24, 3).disc(0, 0.18, 0, 0.3, 16);
            b.box(-0.18, 0.28, 0, 0.16, 0.2, 0.16);
            b.push(mul(move(-0.18, 0.34, 0), rotZ(-0.45)));
            b.box(0, 0.48, 0, 0.1, 0.96, 0.12, 3);
            b.push(mul(move(0, 0.96, 0), rotZ(1.45)));
            b.push(rotX(Math.PI / 2)).cyl(0, 0, 0, 0.09, 0.2, 10, 2).pop();
            b.box(0, 0.42, 0, 0.09, 0.84, 0.11, 3);
            b.push(mul(move(0, 0.84, 0), rotZ(0.55)));
            b.box(0, 0.08, 0, 0.18, 0.16, 0.16);
            b.push(mul(move(-0.12, 0.18, 0), rotZ(1.25)));
            b.cone(0, 0.2, 0, 0.22, 0.44, 0.52, 22);
            b.disc(0, 0.43, 0, 0.3, 18);
            return b.segs;
        },
        chip() {
            const b = new Builder();
            b.box(0, 0, 0, 1.3, 0.26, 1.3, 1);
            b.disc(-0.42, 0.131, -0.42, 0.08, 10);
            b.poly([[-0.35, 0.131, 0.1], [0.35, 0.131, 0.1], [0.35, 0.131, 0.4], [-0.35, 0.131, 0.4]]);
            for (let i = 0; i < 7; i++) {
                const t = -0.54 + i * 0.18;
                for (const s of [-1, 1]) {
                    b.poly([[t, -0.05, s * 0.65], [t, -0.05, s * 0.82], [t, -0.32, s * 0.86]], false);
                    b.poly([[s * 0.65, -0.05, t], [s * 0.82, -0.05, t], [s * 0.86, -0.32, t]], false);
                }
            }
            return b.segs;
        },
    };

    // Which model a device gets: by adapter kind, hardware name, then by what it can do.
    function modelFor(device) {
        const text = `${device.raw?.adapter_kind || ''} ${device.hardware || ''} ${device.name || ''} ${device.id || ''}`.toLowerCase();
        const caps = (device.raw?.capabilities || []).map(c => c.name).join(' ');
        if (device.kind === 'Microphone' || /stick|m5_stick/.test(text)) return 'stick';
        if (/lamp/.test(text)) return 'lamp';
        if (/seeed|rebot|b601/.test(text) || /\barm\./.test(caps)) return 'arm';
        if (/pinecone|pineacam|maixcam|camera/.test(text) || /^vision\./.test(caps)) return 'camera';
        return 'chip';
    }

    // ---------- rendering ----------
    const reduced = matchMedia('(prefers-reduced-motion: reduce)');
    const views = new Set();
    const PAL = {
        live: { near: '#5EE6A0', far: 'rgba(47,163,111,.55)', dot: '#5EE6A0', glow: 'rgba(94,230,160,.9)' },
        off: { near: 'rgba(245,245,245,.32)', far: 'rgba(245,245,245,.10)', dot: 'rgba(245,245,245,.4)', glow: 'rgba(245,245,245,.5)' },
    };

    class View {
        constructor(canvas, kind, { dim = false, scan = false, joints = null } = {}) {
            this.canvas = canvas; this.kind = kind; this.dim = dim; this.joints = joints;
            this.segs = MODELS[kind](joints || undefined);
            this.phase = Math.random() * TAU;
            this.scanStart = scan ? performance.now() : null;
            this.dirty = true;
            views.add(this);
            wake();
        }
        setJoints(joints) {
            const key = JSON.stringify(joints);
            if (key === this.jointKey) return;
            this.jointKey = key; this.segs = MODELS[this.kind](joints); this.dirty = true; wake();
        }
        scan() { this.scanStart = performance.now(); wake(); }
        destroy() { views.delete(this); }
        draw(now) {
            const c = this.canvas;
            if (!c.isConnected) { views.delete(this); return; }
            const dpr = Math.min(2, devicePixelRatio || 1);
            const W = Math.round(c.clientWidth * dpr), H = Math.round(c.clientHeight * dpr);
            if (!W || !H) return;
            if (c.width !== W || c.height !== H) { c.width = W; c.height = H; }
            const ctx = c.getContext('2d');
            ctx.clearRect(0, 0, W, H);
            const still = reduced.matches;
            const yaw = still ? 0.6 : this.phase + now / 1000 * (this.dim ? 0.18 : 0.35);
            const pitch = -0.32;
            const cy = Math.cos(yaw), sy = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch);
            const scale = Math.min(W, H) * 0.4, ox = W / 2, oy = H / 2 + H * 0.02;
            // Scan sweeps from the floor up over 3.2 s; until then only what is below the beam exists.
            let level = Infinity;
            if (this.scanStart !== null && !still) {
                const t = (now - this.scanStart) / 3200;
                if (t >= 1) this.scanStart = null; else level = -1.25 + t * 2.6;
            }
            const pal = this.dim ? PAL.off : PAL.live;
            const near = new Path2D(), far = new Path2D();
            const dots = [];
            const P = (x, y, z) => {
                const x1 = x * cy + z * sy, z1 = -x * sy + z * cy;
                const y2 = y * cp - z1 * sp, z2 = y * sp + z1 * cp;
                const f = 3.2 / (3.2 - z2);
                return [ox + x1 * scale * f, oy - y2 * scale * f, z2];
            };
            for (const s of this.segs) {
                const lowY = Math.min(s[1], s[4]);
                if (lowY > level) continue;
                const a = P(s[0], s[1], s[2]), b = P(s[3], s[4], s[5]);
                const path = a[2] + b[2] > 0 ? near : far;
                path.moveTo(a[0], a[1]); path.lineTo(b[0], b[1]);
                if (level !== Infinity && Math.abs(lowY - level) < 0.18) dots.push(a, b);
            }
            ctx.lineCap = 'round';
            ctx.lineWidth = dpr * 1; ctx.strokeStyle = pal.far; ctx.stroke(far);
            ctx.lineWidth = dpr * 1.3; ctx.strokeStyle = pal.near; ctx.stroke(near);
            // Vertices as a sparse point cloud.
            ctx.fillStyle = pal.dot;
            for (let i = 0; i < this.segs.length; i += 3) {
                const s = this.segs[i];
                if (Math.min(s[1], s[4]) > level) continue;
                const p = P(s[0], s[1], s[2]);
                ctx.fillRect(p[0] - dpr, p[1] - dpr, dpr * 2, dpr * 2);
            }
            if (level !== Infinity) {
                // The beam: a bright ellipse at the scan height with a soft band and sparks on the edges it is building.
                const e = P(0, level, 0), r = P(1.25, level, 0), q = P(0, level, 1.25);
                const rx = Math.hypot(r[0] - e[0], r[1] - e[1]), ry = Math.max(3 * dpr, Math.abs(q[1] - e[1]));
                const g = ctx.createLinearGradient(0, e[1] - 26 * dpr, 0, e[1] + 26 * dpr);
                g.addColorStop(0, 'rgba(94,230,160,0)'); g.addColorStop(.5, 'rgba(94,230,160,.22)'); g.addColorStop(1, 'rgba(94,230,160,0)');
                ctx.fillStyle = g; ctx.fillRect(0, e[1] - 26 * dpr, W, 52 * dpr);
                ctx.strokeStyle = pal.glow; ctx.lineWidth = 1.5 * dpr;
                ctx.beginPath(); ctx.ellipse(e[0], e[1], rx, ry, 0, 0, TAU); ctx.stroke();
                ctx.fillStyle = '#E9FFF3';
                for (const d of dots) ctx.fillRect(d[0] - 1.5 * dpr, d[1] - 1.5 * dpr, 3 * dpr, 3 * dpr);
            }
            this.dirty = false;
        }
    }

    let running = false;
    function frame(now) {
        let animate = false;
        for (const v of views) {
            const moving = !reduced.matches || v.scanStart !== null;
            if (moving || v.dirty) v.draw(now);
            animate = animate || moving;
        }
        running = animate && views.size > 0 && !document.hidden;
        if (running) requestAnimationFrame(frame);
    }
    function wake() { if (!running) { running = true; requestAnimationFrame(frame); } }
    document.addEventListener('visibilitychange', () => { if (!document.hidden) { for (const v of views) v.dirty = true; wake(); } });
    reduced.addEventListener?.('change', () => { for (const v of views) v.dirty = true; wake(); });
    addEventListener('resize', () => { for (const v of views) v.dirty = true; wake(); });

    // Hardware PhysicalOS can drive, for the "Plug in to add" shelf.
    const CATALOG = [
        { model: 'camera', name: 'PineaCam', note: 'Camera', match: /pinecone|pineacam|maixcam/i },
        { model: 'stick', name: 'M5StickS3', note: 'Microphone · screen', match: /stick/i },
        { model: 'arm', name: 'reBot Arm B601', note: '6-axis arm', match: /seeed|rebot|b601/i },
        { model: 'lamp', name: 'Autonomous Lamp', note: 'Robotic lamp', match: /lamp/i },
    ];

    window.Models = { View, modelFor, CATALOG };
})();
