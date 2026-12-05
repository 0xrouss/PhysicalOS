// Kinematic view of the Seeed reBot Arm B601-DM driven by reported joint angles.
// Joint origins, RPY and axes come from the official URDF (Seeed-Projects/reBot-DevArm,
// commit b62b027, Rebot_Arm_description/DM/urdf/ReBot_Arm_DM.urdf). Angles are drawn as
// nominal URDF radians; a real encoder may use a different zero.
(() => {
    const CHAIN = [
        { xyz: [-8.416e-05, 0, 0.08465], rpy: [0, 0, 0], axis: [0, 0, 1], limit: [-2.8, 2.8] },
        { xyz: [0.020084, 0.031625, 0.05555], rpy: [-1.5708, 0, 0], axis: [0, 0, -1], limit: [-3.14, 0] },
        { xyz: [-0.264, 0, 0], rpy: [0, 0, 0], axis: [0, 0, 1], limit: [-3.14, 0] },
        { xyz: [0.2426, -0.054, -0.001625], rpy: [0, 0, 0], axis: [0, 0, 1], limit: [-1.87, 1.57] },
        { xyz: [0.078308, -0.0375, -0.03], rpy: [-1.5708, 0, 0], axis: [0, 0, 1], limit: [-1.57, 1.57] },
        { xyz: [0.028008, 0, 0.04], rpy: [0, 1.5708, 0], axis: [0, 0, 1], limit: [-3.14, 3.14] },
    ];
    const END = { xyz: [0, 0, 0.15539], rpy: [0, -1.5708, 3.1415] };
    const LIMITS = [...CHAIN.map(j => j.limit), [-0.6, 0.6]];

    const mul = (a, b) => {
        const r = new Array(16).fill(0);
        for (let i = 0; i < 4; i++) for (let j = 0; j < 4; j++) for (let k = 0; k < 4; k++) r[i * 4 + j] += a[i * 4 + k] * b[k * 4 + j];
        return r;
    };
    const rot = (axis, t) => {
        const [x, y, z] = axis, c = Math.cos(t), s = Math.sin(t), C = 1 - c;
        return [x * x * C + c, x * y * C - z * s, x * z * C + y * s, 0, y * x * C + z * s, y * y * C + c, y * z * C - x * s, 0,
            z * x * C - y * s, z * y * C + x * s, z * z * C + c, 0, 0, 0, 0, 1];
    };
    const origin = ({ xyz, rpy }) => {
        const t = mul(mul(rot([0, 0, 1], rpy[2]), rot([0, 1, 0], rpy[1])), rot([1, 0, 0], rpy[0]));
        t[3] = xyz[0]; t[7] = xyz[1]; t[11] = xyz[2];
        return t;
    };
    const apply = (m, p) => [m[0] * p[0] + m[1] * p[1] + m[2] * p[2] + m[3], m[4] * p[0] + m[5] * p[1] + m[6] * p[2] + m[7],
        m[8] * p[0] + m[9] * p[1] + m[10] * p[2] + m[11]];

    function forward(q) {
        let m = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
        const points = [[0, 0, 0]];
        CHAIN.forEach((joint, i) => {
            m = mul(mul(m, origin(joint)), rot(joint.axis, q[i] || 0));
            points.push(apply(m, [0, 0, 0]));
        });
        const end = mul(m, origin(END));
        const tip = apply(end, [0, 0, 0]);
        const open = 0.008 + 0.018 * Math.min(1, Math.max(0, ((q[6] || 0) + 0.6) / 1.2));
        const fingers = [-1, 1].map(side => [apply(end, [-0.075, side * open, 0]), apply(end, [0.004, side * open, 0])]);
        return { points, tip, fingers, wrist: points[6] };
    }

    class ArmView {
        constructor(canvas) {
            this.canvas = canvas;
            this.ctx = canvas.getContext('2d');
            this.target = [0, -0.9, -1.9, 0.35, 0, 0, 0];
            this.shown = [...this.target];
            this.yaw = -0.9; this.pitch = 0.42; this.drag = null; this.idle = 0;
            this.trail = [];
            this.fit = null;
            canvas.addEventListener('pointerdown', e => { this.drag = { x: e.clientX, y: e.clientY, yaw: this.yaw, pitch: this.pitch }; canvas.setPointerCapture(e.pointerId); });
            canvas.addEventListener('pointermove', e => {
                if (!this.drag) return;
                this.yaw = this.drag.yaw + (e.clientX - this.drag.x) * 0.01;
                this.pitch = Math.max(-0.1, Math.min(1.3, this.drag.pitch + (e.clientY - this.drag.y) * 0.006));
                this.idle = performance.now();
            });
            canvas.addEventListener('pointerup', () => { this.drag = null; });
            this.loop = this.loop.bind(this);
            this.running = true;
            requestAnimationFrame(this.loop);
        }
        set(joints) { joints.forEach((v, i) => { if (Number.isFinite(v)) this.target[i] = v; }); }
        kick() { if (!this.running) { this.running = true; requestAnimationFrame(this.loop); } }
        // Unit projection: screen-space metres before fitting, with mild perspective.
        unit(p) {
            const cy = Math.cos(this.yaw), sy = Math.sin(this.yaw), cp = Math.cos(this.pitch), sp = Math.sin(this.pitch);
            const x = p[0] * cy - p[1] * sy, y = p[0] * sy + p[1] * cy;
            const depth = y * cp + p[2] * sp;
            const up = p[2] * cp - y * sp;
            const k = 1 / (1 + depth * 0.6);
            return [x * k, -up * k, depth];
        }
        project(p) {
            const [x, y, depth] = this.unit(p);
            const f = this.fit;
            return [f.ox + x * f.scale, f.oy + y * f.scale, depth];
        }
        // Keep the whole arm and a slice of floor in frame whatever the pose, view angle or panel size.
        frame(fk, w, h) {
            const pts = [...fk.points, fk.tip, ...fk.fingers.flat()].map(p => this.unit(p));
            for (let a = 0; a < Math.PI * 2; a += Math.PI / 6) pts.push(this.unit([Math.cos(a) * 0.18, Math.sin(a) * 0.18, 0]));
            const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
            const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
            const top = Math.min(110, h * 0.18);
            const scale = Math.min((w * 0.82) / Math.max(0.3, maxX - minX), (h - top - h * 0.08) / Math.max(0.3, maxY - minY));
            const target = { scale, ox: w / 2 - (minX + maxX) / 2 * scale, oy: top + (h - top - h * 0.06) / 2 - (minY + maxY) / 2 * scale };
            if (!this.fit || Math.abs(this.fit.w - w) > 2 || Math.abs(this.fit.h - h) > 2) this.fit = { ...target, w, h };
            const ease = 0.04;
            for (const key of ['scale', 'ox', 'oy']) this.fit[key] += (target[key] - this.fit[key]) * ease;
            this.fit.w = w; this.fit.h = h;
        }
        loop(now) {
            if (!this.canvas.isConnected) { this.running = false; return; }
            const { canvas, ctx } = this;
            const dpr = window.devicePixelRatio || 1;
            const w = canvas.clientWidth, h = canvas.clientHeight;
            if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
                canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
            }
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            ctx.clearRect(0, 0, w, h);
            if (!this.drag && now - this.idle > 4000) this.yaw += 0.0016;
            this.shown = this.shown.map((v, i) => v + (this.target[i] - v) * 0.09);
            const fk = forward(this.shown);
            this.frame(fk, w, h);
            const P = p => this.project(p);
            const unitScale = this.fit.scale / 700;
            const lw = v => Math.max(v * 0.5, v * unitScale);

            // floor rings
            ctx.lineWidth = 1;
            for (let r = 0.1; r <= 0.5; r += 0.1) {
                ctx.beginPath();
                for (let a = 0; a <= Math.PI * 2 + 0.01; a += Math.PI / 48) {
                    const [x, y] = P([Math.cos(a) * r, Math.sin(a) * r, 0]);
                    a === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
                }
                ctx.strokeStyle = `rgba(150,150,150,${0.16 - r * 0.2})`;
                ctx.stroke();
            }
            [[0.5, 0, 0], [0, 0.5, 0]].forEach(axis => {
                const a = P(axis.map(v => -v)), b = P(axis);
                ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]);
                ctx.strokeStyle = 'rgba(150,150,150,.08)'; ctx.stroke();
            });

            // shadow
            ctx.beginPath();
            fk.points.forEach((p, i) => { const [x, y] = P([p[0], p[1], 0]); i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
            ctx.strokeStyle = 'rgba(0,0,0,.45)'; ctx.lineWidth = lw(14); ctx.lineCap = 'round'; ctx.lineJoin = 'round'; ctx.stroke();

            // end-effector trail
            this.trail.push(fk.tip);
            if (this.trail.length > 90) this.trail.shift();
            this.trail.forEach((p, i) => {
                const [x, y] = P(p);
                ctx.fillStyle = `rgba(107,240,168,${i / this.trail.length * 0.35})`;
                ctx.fillRect(x - 1.5, y - 1.5, 3, 3);
            });

            // base
            const base = [];
            for (let a = 0; a <= Math.PI * 2; a += Math.PI / 24) base.push(P([Math.cos(a) * 0.06, Math.sin(a) * 0.06, 0]));
            ctx.beginPath(); base.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)); ctx.closePath();
            ctx.fillStyle = '#1f1f1f'; ctx.fill(); ctx.strokeStyle = '#3a3a3a'; ctx.lineWidth = 1.5; ctx.stroke();

            // links: back-to-front by depth
            const segments = [];
            for (let i = 0; i < fk.points.length - 1; i++) segments.push({ a: fk.points[i], b: fk.points[i + 1], width: lw(20 - i * 1.8), i });
            segments.push({ a: fk.wrist, b: fk.tip, width: lw(10), i: 7, gripper: true });
            fk.fingers.forEach(([a, b]) => segments.push({ a, b, width: lw(6), i: 8, finger: true }));
            segments.map(s => ({ ...s, pa: P(s.a), pb: P(s.b) }))
                .sort((s, t) => (t.pa[2] + t.pb[2]) - (s.pa[2] + s.pb[2]))
                .forEach(s => {
                    const g = ctx.createLinearGradient(s.pa[0], s.pa[1], s.pb[0], s.pb[1]);
                    const tone = s.finger ? ['#6bf0a8', '#3fb47a'] : s.gripper ? ['#5e5e5e', '#404040'] : ['#e2e2e2', '#9c9c9c'];
                    g.addColorStop(0, tone[0]); g.addColorStop(1, tone[1]);
                    ctx.beginPath(); ctx.moveTo(s.pa[0], s.pa[1]); ctx.lineTo(s.pb[0], s.pb[1]);
                    ctx.strokeStyle = '#060606'; ctx.lineWidth = s.width + 4; ctx.stroke();
                    ctx.strokeStyle = g; ctx.lineWidth = s.width; ctx.stroke();
                });

            // joints
            fk.points.slice(1, 7).forEach((p, i) => {
                const [x, y] = P(p);
                const r = lw(9 - i * 0.6);
                ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2);
                ctx.fillStyle = '#0f0f0f'; ctx.fill();
                ctx.strokeStyle = '#6bf0a8'; ctx.lineWidth = 2.5; ctx.stroke();
                ctx.fillStyle = 'rgba(236,236,236,.7)'; ctx.font = `600 ${Math.round(Math.max(12, 13 * unitScale))}px Inter, ui-sans-serif, system-ui, sans-serif`;
                ctx.fillText(`J${i + 1}`, x + r + 5, y - r);
            });
            requestAnimationFrame(this.loop);
        }
    }

    window.ArmModel = { ArmView, LIMITS };
})();
