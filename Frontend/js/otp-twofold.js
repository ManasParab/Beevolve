/**
 * Beevolve OTP Twofold (Vanilla JS + GSAP port)
 * Preserves the exact twofold capsule spring choreography for 6-character alphanumeric Beevolve OTPs.
 */
(function (global) {
  "use strict";

  const LENGTH = 6;
  const GROUP = 3;

  const FIELD_W = 316;
  const FIELD_H = 120;
  const MID_Y = FIELD_H / 2;

  const HALF_W = 144;
  const CAPSULE = 56;
  const CAP_R = CAPSULE / 2;
  const GAP = FIELD_W - 2 * HALF_W;
  const HINGE_X = FIELD_W / 2;
  const INNER = HINGE_X - (HALF_W - CAP_R);
  const OUTER = HINGE_X - CAP_R;

  const PITCH = HALF_W / GROUP;
  const slotX = (i) =>
    i < GROUP
      ? PITCH / 2 + i * PITCH
      : HALF_W + GAP + PITCH / 2 + (i - GROUP) * PITCH;
  const slotDist = (i) => Math.abs(slotX(i) - HINGE_X);

  const DASH = 10;
  const DASH_W = 3;
  const DIGIT_BASELINE = 9.4;
  const GLYPH_H = 22;
  const CHIP = 44;

  const TICK = { short: 54, long: 112, angleShort: 45, angleLong: 52, stroke: 12 };
  const rad = (deg) => (deg * Math.PI) / 180;
  const shortDx = TICK.short * Math.cos(rad(TICK.angleShort));
  const shortDy = TICK.short * Math.sin(rad(TICK.angleShort));
  const longDx = TICK.long * Math.cos(rad(TICK.angleLong));
  const longDy = TICK.long * Math.sin(rad(TICK.angleLong));

  const VERTEX = {
    x: HINGE_X - (longDx - shortDx) / 2,
    y: MID_Y + Math.max(shortDy, longDy) / 2,
  };

  const GRAVITY = 1160;
  const ABSORB = 26;
  const GREEN_SPEED = 200;

  const SPRINGS = {
    drop: { damping: 0.62, frequency: 2.6 },
    chip: { damping: 0.86, frequency: 3.4 },
    tip: { damping: 0.42, frequency: 2.0 },
    fold: { damping: 0.72, frequency: 1.05 },
    part: { damping: 0.92, frequency: 1.6 },
    rise: { damping: 0.78, frequency: 1.9 },
  };

  const settle = ({ damping, frequency }) =>
    Math.log(250) / (damping * 2 * Math.PI * frequency);

  function springEase(spring) {
    const w = 2 * Math.PI * spring.frequency;
    const z = spring.damping;
    const wd = w * Math.sqrt(1 - z * z);
    const T = settle(spring);
    const x = (t) =>
      1 -
      Math.exp(-z * w * t) *
        (Math.cos(wd * t) + ((z * w) / wd) * Math.sin(wd * t));
    const end = x(T);
    return (p) => (p >= 1 ? 1 : x(p * T) / end);
  }

  function springTimeAt(spring, value) {
    const ease = springEase(spring);
    const T = settle(spring);
    for (let i = 1; i <= 400; i++) {
      if (ease(i / 400) >= value) return (i / 400) * T;
    }
    return T;
  }

  const DROP = { duration: settle(SPRINGS.drop), ease: springEase(SPRINGS.drop) };
  const TIP = { duration: settle(SPRINGS.tip), ease: springEase(SPRINGS.tip) };
  const FOLD = { duration: settle(SPRINGS.fold), ease: springEase(SPRINGS.fold) };
  const PART = { duration: settle(SPRINGS.part), ease: springEase(SPRINGS.part) };
  const POUR_AT = 0.04 + springTimeAt(SPRINGS.fold, 15 / TICK.angleShort);
  const POUR_T = Math.sqrt((2 * slotDist(0)) / GRAVITY) + 0.02;
  const SEAT_AT = POUR_AT + POUR_T;
  const POUR_SETTLE = 0.45;
  const NOTCH = 0.34;

  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const clamp01 = (v) => clamp(v, 0, 1);
  const smooth = (v) => v * v * (3 - 2 * v);
  const n2 = (v) => (Math.round(v * 100) / 100).toString();

  function rgb(hex) {
    let h = String(hex || "").replace("#", "");
    if (h.length === 3) h = h.split("").map((c) => c + c).join("");
    const n = parseInt(h, 16);
    if (Number.isNaN(n)) return [232, 163, 61];
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  const lerp3 = (a, b, t) => [0, 1, 2].map((k) => a[k] + (b[k] - a[k]) * t);
  const cssRgb = (c) =>
    `rgb(${Math.round(c[0])}, ${Math.round(c[1])}, ${Math.round(c[2])})`;

  function setLine(el, x1, y1, x2, y2) {
    el.setAttribute("x1", n2(x1));
    el.setAttribute("y1", n2(y1));
    el.setAttribute("x2", n2(x2));
    el.setAttribute("y2", n2(y2));
  }

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#039;",
    }[c]));
  }

  function normalizeOtp(raw) {
    return String(raw || "")
      .replace(/[^a-zA-Z0-9]/g, "")
      .toUpperCase()
      .slice(0, LENGTH);
  }

  function extractCode(text) {
    const raw = String(text || "");
    const grouped = raw.match(/(?<![A-Za-z0-9])([A-Za-z0-9]{3})[\s-]?([A-Za-z0-9]{3})(?![A-Za-z0-9])/);
    if (grouped) return (grouped[1] + grouped[2]).toUpperCase();
    return raw.replace(/[^a-zA-Z0-9]/g, "").toUpperCase();
  }

  function formatClock(s) {
    const sec = Math.max(0, Math.floor(s));
    return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
  }

  const restArm = () => ({
    angle: 0,
    a: INNER,
    b: OUTER,
    width: CAPSULE,
    bloom: 1,
    ink: 0,
    apart: 0,
    well: 1,
    green: 0,
    band: 0,
    bandAlpha: 0,
  });

  const restDigit = (i) => ({
    char: "",
    d: slotDist(i),
    shift: 0,
    drop: 0,
    scale: 1,
    alpha: 0,
    dot: 1,
  });

  const restHinge = () => ({
    x: HINGE_X,
    y: MID_Y,
    dash: 1,
    dashInk: 0.3,
    dashErr: 0,
    dot: 0,
    dotOk: 0,
    dotErr: 0,
    bang: 0,
    lift: 0,
    shadowOk: 0,
    ring: 0,
    ringAlpha: 0,
  });

  class Fold {
    constructor(root, palette) {
      this.palette = palette;
      this.arms = [restArm(), restArm()];
      this.digits = Array.from({ length: LENGTH }, (_, i) => restDigit(i));
      this.hinge = restHinge();
      this.dirty = true;
      this.lastFilter = "";

      const q = (part) => root.querySelector(`[data-part="${part}"]`);
      this.armEls = [0, 1].map((s) => {
        const well = q(`well-${s}`);
        return {
          well,
          wellLines: Array.from(well.querySelectorAll("line")),
          ink: q(`ink-${s}`),
          band: q(`band-${s}`),
          bandGrad: q(`band-grad-${s}`),
          green: q(`green-${s}`),
        };
      });
      this.digitEls = Array.from({ length: LENGTH }, (_, i) => {
        const g = q(`digit-${i}`);
        return {
          g,
          texts: Array.from(g.querySelectorAll("text")),
          clip: q(`clip-${i}`),
          slotDot: q(`slot-dot-${i}`),
          char: "",
        };
      });
      this.dash = q("dash");
      this.bang = q("bang");
      this.dot = q("dot");
      this.ring = q("ring");
      this.inkLayer = q("ink-layer");

      this.touch = () => {
        this.dirty = true;
      };
      this.onTick = () => {
        if (!this.dirty) return;
        this.dirty = false;
        this.draw();
      };
      gsap.ticker.add(this.onTick);
      this.draw();
    }

    destroy() {
      gsap.ticker.remove(this.onTick);
      this.killTweens();
    }

    killTweens() {
      gsap.killTweensOf([...this.arms, ...this.digits, this.hinge]);
    }

    rest() {
      this.killTweens();
      this.arms = [restArm(), restArm()];
      this.digits = Array.from({ length: LENGTH }, (_, i) => restDigit(i));
      this.hinge = restHinge();
      this.touch();
      this.draw();
    }

    shapeSuccess(from, p, t) {
      const [L, R] = this.arms;
      const H = this.hinge;
      L.angle = from.l + (TICK.angleShort - from.l) * p;
      R.angle = from.r + (TICK.angleLong - from.r) * p;
      H.x = from.x + (VERTEX.x - from.x) * p;
      H.y = from.y + (VERTEX.y - from.y) * p;
      let swallowed = 0;
      let bump = 0;
      for (let s = 0; s < 2; s++) {
        const A = this.arms[s];
        let presence = 0;
        let need = 0;
        let outer = -1;
        for (let k = 0; k < GROUP; k++) {
          const i = s * GROUP + k;
          const D = this.digits[i];
          const d0 = slotDist(i);
          const d = Math.max(0, d0 - 0.5 * GRAVITY * t * t);
          const pres = clamp01(d / ABSORB);
          D.d = d;
          D.shift = 0;
          D.scale = 0.45 + 0.55 * smooth(pres);
          D.alpha = smooth(clamp01((d - 6) / (ABSORB - 8)));
          presence += pres;
          if (pres > 0) {
            const hold = smooth(clamp01((pres - 0.05) / 0.45));
            need = Math.max(
              need,
              TICK.stroke + (GLYPH_H * D.scale + 9 - TICK.stroke) * hold
            );
            outer = Math.max(outer, d);
          }
          const arrive = Math.sqrt((2 * d0) / GRAVITY);
          const since = t - arrive;
          if (since >= 0) {
            swallowed++;
            bump +=
              1.3 * Math.exp(-since / 0.07) * (1 - Math.exp(-since / 0.012));
          }
        }
        const finalLen = s === 0 ? TICK.short : TICK.long;
        const thinning =
          TICK.stroke +
          (CAPSULE - TICK.stroke) * (presence / GROUP) * (1 - 0.22 * clamp01(p));
        A.width = Math.max(TICK.stroke, thinning, need);
        A.b = outer < 0 ? finalLen : clamp(outer - 4, finalLen, OUTER);
        A.a = 0;
      }
      H.dot = 4.5 + (TICK.stroke / 2 - 4.5) * (swallowed / LENGTH) + bump;
      this.touch();
    }

    draw() {
      const H = this.hinge;
      const P = this.palette;

      for (let s = 0; s < 2; s++) {
        const A = this.arms[s];
        const e = this.armEls[s];
        const sg = s === 0 ? -1 : 1;
        const th = (A.angle * Math.PI) / 180;
        const ux = sg * Math.cos(th);
        const uy = -Math.sin(th);
        const px = (d) => H.x + ux * d;
        const py = (d) => H.y + uy * d;

        const w0 = HINGE_X + sg * (INNER + A.apart);
        const w1 = HINGE_X + sg * (OUTER + A.apart);
        for (const l of e.wellLines) setLine(l, w0, MID_Y, w1, MID_Y);
        e.well.setAttribute("opacity", n2(A.well));

        const w = A.width * A.bloom;
        const a = A.a + A.apart;
        const b = A.b + A.apart;
        setLine(e.ink, px(a), py(a), px(b), py(b));
        e.ink.setAttribute("stroke-width", n2(w));
        e.ink.setAttribute("opacity", w < 0.4 ? "0" : n2(A.ink));

        if (A.bandAlpha > 0.01 && A.ink > 0.01) {
          const c = OUTER * (1 - A.band);
          e.bandGrad.setAttribute("x1", n2(px(c + 20)));
          e.bandGrad.setAttribute("y1", n2(py(c + 20)));
          e.bandGrad.setAttribute("x2", n2(px(c - 20)));
          e.bandGrad.setAttribute("y2", n2(py(c - 20)));
          setLine(e.band, px(a), py(a), px(b), py(b));
          e.band.setAttribute("stroke-width", n2(w));
          e.band.setAttribute("opacity", n2(A.bandAlpha * A.ink));
        } else {
          e.band.setAttribute("opacity", "0");
        }

        if (A.green > 0.2) {
          setLine(e.green, px(0), py(0), px(A.green), py(A.green));
          e.green.setAttribute(
            "stroke-width",
            n2(Math.max(TICK.stroke, A.width) + 0.6)
          );
          e.green.setAttribute("opacity", n2(A.ink));
        } else {
          e.green.setAttribute("opacity", "0");
        }

        for (let k = 0; k < GROUP; k++) {
          const i = s * GROUP + k;
          const D = this.digits[i];
          const de = this.digitEls[i];
          if (de.char !== D.char) {
            de.char = D.char;
            for (const t of de.texts) t.textContent = D.char;
          }
          const dd = D.d + D.shift + A.apart;
          const x = px(dd);
          const y = py(dd) + D.drop;
          const rot = sg < 0 ? A.angle : -A.angle;
          de.g.setAttribute(
            "transform",
            `translate(${n2(x)} ${n2(y)}) rotate(${n2(rot)}) scale(${n2(D.scale)})`
          );
          de.g.setAttribute("opacity", n2(D.alpha));

          const cover =
            w < 0.4 || A.ink < 0.01
              ? null
              : [Math.min(A.a, A.b) - w / 2, Math.max(A.a, A.b) + w / 2];
          const on = de.texts[1];
          if (!cover) {
            de.clip.setAttribute("width", "0");
            on.setAttribute("opacity", "0");
          } else {
            const ref = D.d + D.shift;
            const lo = (sg < 0 ? ref - cover[1] : cover[0] - ref) / D.scale;
            const hi = (sg < 0 ? ref - cover[0] : cover[1] - ref) / D.scale;
            de.clip.setAttribute("x", n2(Math.max(-40, lo)));
            de.clip.setAttribute(
              "width",
              n2(Math.max(0, Math.min(40, hi) - Math.max(-40, lo)))
            );
            on.setAttribute("opacity", n2(A.ink));
          }

          de.slotDot.setAttribute("cx", n2(slotX(i) + sg * A.apart));
          de.slotDot.setAttribute("r", n2(2.5 * (0.4 + 0.6 * D.dot)));
          de.slotDot.setAttribute("opacity", n2(D.dot * A.well));
        }
      }

      const err = rgb(P.err);
      setLine(
        this.dash,
        H.x - (DASH / 2) * H.dash,
        H.y,
        H.x + (DASH / 2) * H.dash,
        H.y
      );
      this.dash.setAttribute(
        "stroke",
        cssRgb(lerp3(rgb(P.dash), err, H.dashErr))
      );
      this.dash.setAttribute("opacity", H.dash < 0.02 ? "0" : n2(H.dashInk));

      const dotColor = cssRgb(
        lerp3(lerp3(rgb(P.hinge), rgb(P.ok), H.dotOk), err, H.dotErr)
      );
      this.dot.setAttribute("cx", n2(H.x));
      this.dot.setAttribute("cy", n2(H.y + 9 * H.bang));
      this.dot.setAttribute("r", n2(Math.max(0, H.dot)));
      this.dot.setAttribute("fill", dotColor);
      this.dot.setAttribute("opacity", H.dot < 0.15 ? "0" : "1");

      setLine(this.bang, H.x, H.y + 2, H.x, H.y + 2 - 14 * H.bang);
      this.bang.setAttribute(
        "opacity",
        H.bang < 0.02 ? "0" : n2(clamp01(H.bang * 3))
      );

      this.ring.setAttribute("cx", n2(HINGE_X));
      this.ring.setAttribute("cy", n2(MID_Y));
      this.ring.setAttribute("r", n2(H.ring));
      this.ring.setAttribute("opacity", n2(H.ringAlpha));

      const lift = H.lift;
      let filter = "none";
      if (lift > 0.005) {
        const c = lerp3(rgb(P.shadow), rgb(P.ok), H.shadowOk).map(Math.round);
        const alpha = (P.shadowAlpha + (0.34 - P.shadowAlpha) * H.shadowOk) * lift;
        filter = `drop-shadow(0px ${n2(6 * lift)}px ${n2(14 * lift)}px rgba(${c[0]}, ${c[1]}, ${c[2]}, ${alpha.toFixed(3)}))`;
      }
      if (filter !== this.lastFilter) {
        this.lastFilter = filter;
        this.inkLayer.style.filter = filter;
      }
    }
  }

  /* ------------------------------------------------ Choreography timelines */
  const timeline = (f, vars = {}) => gsap.timeline({ ...vars, onUpdate: f.touch });
  const side = (f, s) => f.digits.slice(s * GROUP, s * GROUP + GROUP);

  function dropIn(f, i, char, delay = 0, reduce = false) {
    const D = f.digits[i];
    gsap.killTweensOf(D);
    gsap.set(D, {
      char,
      d: slotDist(i),
      shift: 0,
      drop: reduce ? 0 : -11,
      scale: reduce ? 1 : 1.12,
      alpha: 0,
    });
    f.touch();
    const t = timeline(f, { delay });
    if (!reduce) t.to(D, { drop: 0, scale: 1, ...DROP }, 0);
    t.to(D, { alpha: 1, duration: reduce ? 0.12 : 0.07, ease: "power1.out" }, 0);
    t.to(D, { dot: 0, duration: 0.12, ease: "power2.in" }, 0);
    return t;
  }

  function liftOut(f, i) {
    const D = f.digits[i];
    gsap.killTweensOf(D);
    gsap.to(D, {
      drop: 6,
      alpha: 0,
      duration: 0.14,
      ease: "power2.in",
      onUpdate: f.touch,
      onComplete: () => {
        D.char = "";
        D.drop = 0;
        D.shift = 0;
        f.touch();
      },
    });
    gsap.to(D, {
      dot: 1,
      duration: 0.12,
      delay: 0.04,
      ease: "power2.out",
      onUpdate: f.touch,
    });
  }

  function tip(f, s) {
    const A = f.arms[s];
    const t = timeline(f);
    t.to(A, { angle: 4.5, duration: 0.16, ease: "power2.out", overwrite: "auto" }, 0);
    t.to(A, { angle: 0, ...TIP }, 0.16);
    t.to(side(f, s), { shift: -3, duration: 0.16, ease: "power2.out" }, 0);
    t.to(side(f, s), { shift: 0, ...TIP }, 0.16);
    return t;
  }

  function setHalf(f, s, opts = {}) {
    const A = f.arms[s];
    const fromInner = s === 0;
    gsap.killTweensOf(A, "a,b,bloom,ink,width,angle,well");
    gsap.set(A, {
      a: fromInner ? INNER : OUTER,
      b: fromInner ? INNER : OUTER,
      bloom: 0,
      ink: 1,
      width: CAPSULE,
      angle: 0,
      well: 1,
    });
    f.touch();
    const t = timeline(f, { delay: opts.delay ?? 0 });
    t.to(A, { bloom: 1, duration: 0.1, ease: "power2.out" }, 0);
    t.to(
      A,
      fromInner
        ? { b: OUTER, duration: 0.22, ease: "power3.inOut" }
        : { a: INNER, duration: 0.22, ease: "power3.inOut" },
      0
    );
    t.to(f.hinge, { dashInk: 1, lift: 1, duration: 0.22, ease: "power2.out" }, 0);
    t.to(A, { well: 0, duration: 0.1 }, 0.22);
    if (opts.tease !== false) t.add(tip(f, s), 0.22);
    return t;
  }

  function unsetHalf(f, s, otherSet) {
    const A = f.arms[s];
    gsap.killTweensOf(A, "a,b,bloom,ink,width,angle,well");
    gsap.killTweensOf(side(f, s), "shift");
    if (!otherSet) gsap.killTweensOf(f.hinge, "dashInk,lift");
    const t = timeline(f);
    t.to(A, { well: 1, duration: 0.08 }, 0);
    t.to(A, { ink: 0, angle: 0, duration: 0.16, ease: "power1.out" }, 0);
    t.to(side(f, s), { shift: 0, duration: 0.16 }, 0);
    if (!otherSet) t.to(f.hinge, { dashInk: 0.3, lift: 0, duration: 0.16 }, 0);
    return t;
  }

  function joinArms(f, reduce = false) {
    gsap.set(f.hinge, { dotOk: 0, dotErr: 0 });
    const t = timeline(f);
    t.to(
      f.arms,
      { a: 0, duration: reduce ? 0.15 : 0.28, ease: "power3.inOut", overwrite: "auto" },
      0
    );
    t.to(f.hinge, { dash: 0, duration: 0.14, ease: "power2.in", overwrite: "auto" }, 0);
    t.fromTo(
      f.hinge,
      { dot: 0 },
      {
        dot: 3,
        duration: reduce ? 0.15 : 0.26,
        ease: reduce ? "none" : "back.out(2.6)",
        immediateRender: false,
      },
      reduce ? 0.1 : 0.18
    );
    return t;
  }

  function notch(f, n, reduce = false) {
    const t = timeline(f);
    if (reduce) {
      t.to(f.hinge, { dot: 4, duration: 0.08 }, 0.2);
      t.to(f.hinge, { dot: 3, duration: 0.12 }, 0.28);
      return t;
    }
    const depth = -Math.min(3, n);
    t.fromTo(
      f.arms,
      { band: 0 },
      { band: 1, duration: 0.22, ease: "power1.in", immediateRender: false },
      0
    );
    t.fromTo(
      f.arms,
      { bandAlpha: 0 },
      { bandAlpha: 1, duration: 0.08, ease: "none", immediateRender: false },
      0
    );
    t.to(f.arms, { bandAlpha: 0, duration: 0.07, ease: "power1.in" }, 0.18);
    t.to(f.hinge, { dot: 4.2, duration: 0.06, ease: "power2.out" }, 0.21);
    t.to(f.hinge, { dot: 3, duration: 0.16, ease: "power2.inOut" }, 0.27);
    t.to(
      f.arms,
      { angle: depth, duration: 0.14, ease: "back.out(2.2)", overwrite: "auto" },
      0.21
    );
    t.to(f.hinge, { lift: 1 - 0.1 * Math.min(3, n), duration: 0.14 }, 0.21);
    return t;
  }

  function successReduced(f, hooks) {
    const H = f.hinge;
    const [L, R] = f.arms;
    const t = timeline(f);
    t.to([L, R], { ink: 0, duration: 0.15 }, 0);
    t.to(f.digits, { alpha: 0, duration: 0.15 }, 0);
    t.to(H, { dot: 0, duration: 0.15 }, 0);
    t.call(
      () => {
        Object.assign(L, {
          angle: TICK.angleShort,
          a: 0,
          b: TICK.short,
          width: TICK.stroke,
          green: TICK.short,
          apart: 0,
        });
        Object.assign(R, {
          angle: TICK.angleLong,
          a: 0,
          b: TICK.long,
          width: TICK.stroke,
          green: TICK.long,
          apart: 0,
        });
        Object.assign(H, { x: VERTEX.x, y: VERTEX.y, dotOk: 1, shadowOk: 1 });
        f.touch();
      },
      [],
      0.16
    );
    t.to([L, R], { ink: 1, duration: 0.25 }, 0.16);
    t.to(H, { dot: TICK.stroke / 2, duration: 0.25 }, 0.16);
    t.call(hooks.onSeat, [], 0.4);
    t.call(hooks.onText, [], 0.4);
    t.call(hooks.onActions, [], 0.45);
    t.call(hooks.onDone, [], 0.6);
    return t;
  }

  function success(f, hooks, reduce = false) {
    if (reduce) return successReduced(f, hooks);
    const H = f.hinge;
    const [L, R] = f.arms;
    const from = { l: L.angle, r: R.angle, x: H.x, y: H.y };
    const st = { p: 0, t: 0 };
    const shape = () => f.shapeSuccess(from, st.p, st.t);
    const t = timeline(f);
    t.to(H, { dotOk: 1, duration: 0.12, ease: "power1.out" }, 0);
    t.to(H, { dot: 4.5, duration: 0.22, ease: "back.out(2.4)" }, 0);
    t.to(f.arms, { bandAlpha: 0, duration: 0.08 }, 0);
    t.to(st, { p: 1, ...FOLD, onUpdate: shape }, 0.04);
    t.to(
      st,
      { t: POUR_T + POUR_SETTLE, duration: POUR_T + POUR_SETTLE, ease: "none", onUpdate: shape },
      POUR_AT
    );
    t.to(L, { green: TICK.short, duration: TICK.short / GREEN_SPEED, ease: "power1.inOut" }, SEAT_AT + 0.02);
    t.to(R, { green: TICK.long, duration: TICK.long / GREEN_SPEED, ease: "power1.inOut" }, SEAT_AT + 0.02);
    t.to(H, { shadowOk: 1, lift: 1, duration: 0.45, ease: "power1.out" }, SEAT_AT);
    t.call(hooks.onSeat, [], SEAT_AT);
    t.call(hooks.onText, [], SEAT_AT + 0.26);
    t.fromTo(
      H,
      { ring: 52, ringAlpha: 0.5 },
      { ring: 124, ringAlpha: 0, duration: 0.9, ease: "power2.out", immediateRender: false },
      SEAT_AT + 0.5
    );
    t.call(hooks.onActions, [], SEAT_AT + 0.56);
    t.call(hooks.onDone, [], SEAT_AT + 1.2);
    return t;
  }

  function failure(f, hooks, reduce = false) {
    const H = f.hinge;
    const k = reduce ? 0.5 : 1;
    const t = timeline(f);
    t.to(H, { dotErr: 1, duration: 0.12, ease: "power1.out" }, 0);
    t.to(f.arms, { well: 1, duration: 0.1 }, 0.04);
    t.to(H, { lift: 0, duration: 0.4 }, 0.08);
    t.to(H, { bang: 1, duration: reduce ? 0.15 : 0.32, ease: reduce ? "none" : "back.out(1.8)" }, 0.1);
    t.to(H, { dot: 2.4, duration: 0.2 }, 0.1);
    if (reduce) {
      t.to(f.arms, { a: INNER, apart: 10, angle: 0, bandAlpha: 0, duration: 0.2 }, 0.04);
      t.to(f.arms, { ink: 0, duration: 0.14 }, 0.08);
    } else {
      t.to(f.arms, { a: INNER, duration: 0.2, ease: "power2.out" }, 0.04);
      t.to(f.arms, { apart: 10, angle: 0, bandAlpha: 0, ...PART }, 0.04);
      t.to(f.arms, { a: OUTER, duration: 0.34, ease: "power2.inOut" }, 0.24);
      t.to(f.arms, { bloom: 0, duration: 0.1, ease: "power2.in" }, 0.5);
    }
    t.set(f.arms, { ink: 0, a: INNER, b: OUTER, bloom: 1 }, 0.62);
    for (let n = 0; n < LENGTH; n++) {
      const D = f.digits[LENGTH - 1 - n];
      t.to(D, { drop: 10, alpha: 0, duration: 0.18 * k, ease: "power2.in" }, 1.0 + n * 0.045 * k);
      t.to(D, { dot: 1, duration: 0.14, ease: "power2.out" }, 1.08 + n * 0.045 * k);
    }
    t.call(hooks.onEvidence, [], 1.05);
    t.to(H, { bang: 0, dot: 0, duration: 0.22, ease: "power2.in" }, 1.36);
    t.set(H, { dotErr: 0 }, 1.6);
    t.fromTo(
      H,
      { dash: 0, dashErr: 1, dashInk: 1 },
      { dash: 1, duration: 0.2, ease: "power2.out", immediateRender: false },
      1.5
    );
    t.to(H, { dashErr: 0, dashInk: 0.3, duration: 0.3, ease: "power1.inOut" }, 1.62);
    if (reduce) t.to(f.arms, { apart: 0, duration: 0.2 }, 1.38);
    else t.to(f.arms, { apart: 0, ...PART }, 1.38);
    t.call(
      () => {
        for (const D of f.digits) Object.assign(D, { char: "", drop: 0, shift: 0 });
        f.touch();
        hooks.onReady();
      },
      [],
      1.6
    );
    return t;
  }

  function release(f, reduce = false) {
    const t = timeline(f);
    if (reduce) t.to(f.arms, { a: INNER, angle: 0, bandAlpha: 0, duration: 0.2 }, 0);
    else t.to(f.arms, { a: INNER, angle: 0, bandAlpha: 0, ...PART }, 0);
    t.to(f.hinge, { dot: 0, duration: 0.16, ease: "power2.in" }, 0);
    t.to(f.hinge, { dash: 1, duration: 0.2, ease: "power2.out" }, 0.16);
    return t;
  }

  /* ------------------------------------------------ Crisp Vanilla Swap helper */
  function createSwap(container) {
    let lastKey = null;
    let currentEl = container.querySelector(".tf-swap__item");
    if (!currentEl) {
      currentEl = document.createElement("span");
      currentEl.className = "tf-swap__item";
      container.replaceChildren(currentEl);
    }

    return function swapTo(key, html, { delay = 0, reduce = false } = {}) {
      if (key === lastKey) {
        if (currentEl) currentEl.innerHTML = html;
        return;
      }
      if (lastKey === null) {
        lastKey = key;
        currentEl.innerHTML = html;
        return;
      }
      lastKey = key;
      const prevEl = currentEl;
      const prevOpacity = prevEl?.style.opacity ? Number(prevEl.style.opacity) : 1;
      const prevY = prevEl ? Number(gsap.getProperty(prevEl, "y")) || 0 : 0;
      if (prevEl) {
        gsap.killTweensOf(prevEl);
        prevEl.setAttribute("aria-hidden", "true");
        gsap.fromTo(
          prevEl,
          { opacity: prevOpacity, y: prevY },
          {
            y: reduce ? prevY : prevY - 6,
            opacity: 0,
            duration: reduce ? 0.15 : 0.13,
            ease: "power2.in",
            onComplete: () => prevEl.remove(),
          }
        );
      }

      const nextEl = document.createElement("span");
      nextEl.className = "tf-swap__item";
      nextEl.innerHTML = html;
      container.appendChild(nextEl);
      currentEl = nextEl;

      if (reduce) {
        gsap.fromTo(nextEl, { opacity: 0, y: 0 }, { opacity: 1, duration: 0.2, delay });
      } else {
        gsap.fromTo(
          nextEl,
          { y: 7, opacity: 0 },
          { y: 0, opacity: 1, duration: 0.28, delay: 0.1 + delay, ease: "power3.out" }
        );
      }
    };
  }

  /* ------------------------------------------------ Public Widget API */
  let uidSeq = 0;

  function mount(hostEl, options = {}) {
    if (!hostEl) throw new Error("Mount container is required.");
    if (typeof gsap === "undefined") {
      throw new Error("GSAP is required for BeevolveOtpTwofold.");
    }

    const uid = `tf_${++uidSeq}`;
    const reduce = Boolean(
      global.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches
    );

    let cfg = {
      badge: "Email verification",
      title: "Enter verification code",
      verifiedTitle: "Verified",
      verifiedSubtitle: "Your email has been verified.",
      continueLabel: "Continue",
      hint: "Code expires in 10 minutes.",
      destination: "your email",
      resendAfter: 60,
      onVerify: async () => ({ ok: false, message: "Verification handler missing." }),
      onResend: async () => {},
      onResult: null,
      onVerified: null,
      onContinue: null,
      ...options,
    };

    const wellGroups = [0, 1]
      .map(
        (s) => `
        <g data-part="well-${s}">
          <line class="tf__well-ring" stroke-width="${CAPSULE + 2}" stroke-linecap="round"></line>
          <line class="tf__well-fill" stroke-width="${CAPSULE}" stroke-linecap="round"></line>
          <line stroke="url(#${uid}-shade)" stroke-width="${CAPSULE}" stroke-linecap="round"></line>
        </g>`
      )
      .join("");

    const slotDots = Array.from({ length: LENGTH }, (_, i) =>
      `<circle data-part="slot-dot-${i}" class="tf__slot-dot" cx="${slotX(i)}" cy="${MID_Y}" r="2.5"></circle>`
    ).join("");

    const bandGrads = [0, 1]
      .map(
        (s) => `
        <linearGradient id="${uid}-band-${s}" data-part="band-grad-${s}" gradientUnits="userSpaceOnUse">
          <stop offset="0" class="tf__band-stop" stop-opacity="0"></stop>
          <stop offset="0.5" class="tf__band-stop"></stop>
          <stop offset="1" class="tf__band-stop" stop-opacity="0"></stop>
        </linearGradient>`
      )
      .join("");

    const inkLines = [0, 1]
      .map(
        (s) =>
          `<line data-part="ink-${s}" class="tf__ink-line" stroke-linecap="round" opacity="0"></line>`
      )
      .join("");
    const bandLines = [0, 1]
      .map(
        (s) =>
          `<line data-part="band-${s}" stroke="url(#${uid}-band-${s})" stroke-linecap="round" opacity="0"></line>`
      )
      .join("");
    const greenLines = [0, 1]
      .map(
        (s) =>
          `<line data-part="green-${s}" class="tf__green" stroke-linecap="round" opacity="0"></line>`
      )
      .join("");

    const clipPaths = Array.from({ length: LENGTH }, (_, i) =>
      `<clipPath id="${uid}-clip-${i}"><rect data-part="clip-${i}" x="0" y="-40" width="0" height="80"></rect></clipPath>`
    ).join("");

    const digitGroups = Array.from({ length: LENGTH }, (_, i) =>
      `<g data-part="digit-${i}" opacity="0">
        <text class="tf__digit" text-anchor="middle" y="${DIGIT_BASELINE}"></text>
        <text class="tf__digit tf__digit--on" text-anchor="middle" y="${DIGIT_BASELINE}" clip-path="url(#${uid}-clip-${i})" opacity="0"></text>
      </g>`
    ).join("");

    hostEl.innerHTML = `
      <div class="tf" role="group" aria-labelledby="${uid}-title">
        <div class="tf__card" data-part="card">
          <div class="tf__badge">
            <span class="tf__badge-dot" aria-hidden="true"></span>
            <span data-part="badge-text">${escapeHtml(cfg.badge)}</span>
          </div>
          <h2 class="tf__title" id="${uid}-title">
            <span class="tf-swap" data-part="swap-title"><span class="tf-swap__item"></span></span>
          </h2>
          <p class="tf__sub" id="${uid}-sub">
            <span class="tf-swap" data-part="swap-sub"><span class="tf-swap__item"></span></span>
          </p>

          <div class="tf__field" data-part="field">
            <svg class="tf__layer" width="${FIELD_W}" height="${FIELD_H}" viewBox="0 0 ${FIELD_W} ${FIELD_H}" aria-hidden="true">
              <defs>
                <linearGradient id="${uid}-shade" gradientUnits="userSpaceOnUse" x1="0" y1="${MID_Y - CAPSULE / 2}" x2="0" y2="${MID_Y - 8}">
                  <stop offset="0" class="tf__shade-stop"></stop>
                  <stop offset="1" class="tf__shade-stop" stop-opacity="0"></stop>
                </linearGradient>
              </defs>
              ${wellGroups}
              ${slotDots}
            </svg>

            <div class="tf__chip" data-part="chip" aria-hidden="true">
              <span class="tf__caret" data-part="caret"></span>
            </div>

            <svg class="tf__layer" data-part="ink-layer" width="${FIELD_W}" height="${FIELD_H}" viewBox="0 0 ${FIELD_W} ${FIELD_H}" aria-hidden="true">
              <defs>${bandGrads}</defs>
              ${inkLines}
              ${bandLines}
              ${greenLines}
            </svg>

            <svg class="tf__layer" width="${FIELD_W}" height="${FIELD_H}" viewBox="0 0 ${FIELD_W} ${FIELD_H}" aria-hidden="true">
              <defs>${clipPaths}</defs>
              ${digitGroups}
            </svg>

            <svg class="tf__layer" width="${FIELD_W}" height="${FIELD_H}" viewBox="0 0 ${FIELD_W} ${FIELD_H}" aria-hidden="true">
              <circle data-part="ring" class="tf__ring" r="0" stroke-width="1.25" opacity="0"></circle>
              <line data-part="dash" stroke-width="${DASH_W}" stroke-linecap="round"></line>
              <line data-part="bang" class="tf__bang" stroke-width="3.5" stroke-linecap="round" opacity="0"></line>
              <circle data-part="dot" r="0" opacity="0"></circle>
            </svg>

            <input
              data-part="input"
              class="tf__input"
              type="text"
              inputmode="text"
              autocapitalize="characters"
              autocomplete="one-time-code"
              name="one-time-code"
              enterkeyhint="done"
              spellcheck="false"
              maxlength="6"
              aria-label="6-character verification code"
              aria-describedby="${uid}-sub ${uid}-status"
            />
          </div>

          <div class="tf__status" id="${uid}-status">
            <span class="tf-swap" data-part="swap-status"><span class="tf-swap__item"></span></span>
          </div>

          <div class="tf__actions">
            <div class="tf__row" data-part="row-entry">
              <button type="button" class="tf__link" data-part="btn-paste">
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <rect x="8" y="2" width="8" height="4" rx="1.2"></rect>
                  <path d="M16 4h1.5A2.5 2.5 0 0 1 20 6.5v13a2.5 2.5 0 0 1-2.5 2.5h-11A2.5 2.5 0 0 1 4 19.5v-13A2.5 2.5 0 0 1 6.5 4H8"></path>
                </svg>
                Paste code
              </button>
              <button type="button" class="tf__resend" data-part="btn-resend">Resend code</button>
            </div>
            <div class="tf__row tf__row--done" data-part="row-done">
              <button type="button" class="tf__continue" data-part="btn-continue" tabindex="-1">
                <span data-part="continue-label">${escapeHtml(cfg.continueLabel)}</span>
                <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M5 12h14"></path>
                  <path d="m13 6 6 6-6 6"></path>
                </svg>
              </button>
            </div>
          </div>

          ${cfg.hint ? `<div class="tf__hint" data-part="hint">${escapeHtml(cfg.hint)}</div>` : ""}
        </div>
        <span class="tf__sr" role="status" aria-live="polite" data-part="sr"></span>
      </div>
    `;

    const root = hostEl.querySelector(".tf");
    const q = (part) => root.querySelector(`[data-part="${part}"]`);
    const cardEl = q("card");
    const fieldEl = q("field");
    const chipEl = q("chip");
    const caretEl = q("caret");
    const inputEl = q("input");
    const entryRowEl = q("row-entry");
    const doneRowEl = q("row-done");
    const pasteBtn = q("btn-paste");
    const resendBtn = q("btn-resend");
    const continueBtn = q("btn-continue");
    const continueLabelEl = q("continue-label");
    const srEl = q("sr");

    const swapTitle = createSwap(q("swap-title"));
    const swapSub = createSwap(q("swap-sub"));
    const swapStatus = createSwap(q("swap-status"));

    const palette = {
      hinge: "#f3ede1",
      dash: "#f3ede1",
      ok: "#7ea678",
      err: "#d9704f",
      shadow: "#000000",
      shadowAlpha: 0.65,
    };

    const fold = new Fold(root, palette);
    gsap.set(chipEl, { x: slotX(0) - CHIP / 2, opacity: 0, scale: 0.6 });

    let code = "";
    let stage = "entry"; // 'entry' | 'checking' | 'verified' | 'locked'
    let focused = false;
    let keyboardUsed = false;
    let setHalves = [false, false];
    let chipShown = false;
    let run = 0;
    let busyUntil = 0;
    let live = [];
    let failTl = null;
    let pendingFailure = null;
    let releaseTl = null;
    let dimTween = null;
    let blinkTween = null;
    let deadline = 0;
    let secondsLeft = 0;
    let sending = false;
    let verifiedDone = false;

    const now = () => gsap.globalTimeline.time();
    const track = (anim) => {
      live.push(anim);
      if (live.length > 80) {
        live = live.filter((x) => x.isActive() || x.progress() < 1);
      }
      return anim;
    };
    const at = (time, fn) =>
      track(gsap.delayedCall(Math.max(0, time - now()), fn));

    function setHeader(isVerified) {
      swapTitle(isVerified ? "verified" : "entry", isVerified ? escapeHtml(cfg.verifiedTitle) : escapeHtml(cfg.title), { reduce });
      swapSub(
        isVerified ? "verified" : "entry",
        isVerified
          ? escapeHtml(cfg.verifiedSubtitle)
          : `Enter the 6-character code we sent to<br><span class="tf__dest">${escapeHtml(cfg.destination)}</span>`,
        { delay: 0.05, reduce }
      );
    }

    function setNotice(kind, opts = {}) {
      let key = kind;
      let html = "&nbsp;";
      let delay = 0;
      const errMsg = escapeHtml(opts.message || "Incorrect code");
      if (kind === "checking") {
        html = "Checking…";
      } else if (kind === "wrong") {
        key = `wrong-${Date.now()}`;
        delay = 0.18;
        html = `<span class="tf__err">${errMsg}</span>`;
      } else if (kind === "evidence") {
        key = `evidence-${opts.code}-${Date.now()}`;
        const c = String(opts.code || "");
        const split = `${escapeHtml(c.slice(0, GROUP))} ${escapeHtml(c.slice(GROUP))}`;
        html = `<span class="tf__struck">${split}</span> <span class="tf__err">${errMsg}</span>`;
      } else if (kind === "locked") {
        html = `<span class="tf__err">${escapeHtml(opts.message || "Too many attempts · Get a new code")}</span>`;
      } else if (kind === "offline") {
        html = `Couldn’t check the code · <button type="button" class="tf__inline" data-part="retry-verify">Try again</button>`;
      } else if (kind === "sending") {
        html = "Sending a new code…";
      } else if (kind === "sent") {
        html = "New code sent";
      } else if (kind === "resendFailed") {
        html = `${escapeHtml(opts.message || "Couldn’t send a new code")} · <button type="button" class="tf__inline" data-part="retry-resend">Try again</button>`;
      }
      swapStatus(key, html, { delay, reduce });
      const retryVerify = root.querySelector('[data-part="retry-verify"]');
      if (retryVerify) retryVerify.onclick = () => void submit();
      const retryResend = root.querySelector('[data-part="retry-resend"]');
      if (retryResend) retryResend.onclick = () => void doResend();

      const invalid = kind === "wrong" || kind === "evidence" || kind === "locked";
      inputEl.setAttribute("aria-invalid", invalid ? "true" : "false");
    }

    function syncControls() {
      inputEl.readOnly = stage !== "entry";
      inputEl.disabled = stage === "verified" || stage === "locked";
      inputEl.setAttribute("aria-busy", stage === "checking" ? "true" : "false");
      pasteBtn.disabled = stage !== "entry";
      resendBtn.disabled =
        sending || secondsLeft > 0 || stage === "checking" || stage === "verified";
      if (secondsLeft > 0) {
        resendBtn.textContent = `Resend in ${formatClock(secondsLeft)}`;
      } else {
        resendBtn.textContent = sending ? "Sending…" : "Resend code";
      }
    }

    function showDoneRow(show) {
      verifiedDone = show;
      continueBtn.tabIndex = show ? 0 : -1;
      if (!show) {
        gsap.set(entryRowEl, { opacity: 1, y: 0, visibility: "visible" });
        gsap.set(doneRowEl, { opacity: 0, y: 12, visibility: "hidden" });
        return;
      }
      gsap.to(entryRowEl, {
        opacity: 0,
        y: -6,
        duration: 0.15,
        ease: "power2.in",
        onComplete: () => gsap.set(entryRowEl, { visibility: "hidden" }),
      });
      gsap.set(doneRowEl, { visibility: "visible" });
      gsap.fromTo(
        doneRowEl,
        { opacity: 0, y: 14 },
        { opacity: 1, duration: 0.24, delay: 0.14, ease: "power1.out" }
      );
      gsap.to(doneRowEl, {
        y: 0,
        delay: 0.14,
        duration: settle(SPRINGS.rise),
        ease: springEase(SPRINGS.rise),
      });
    }

    function restartBlink() {
      blinkTween?.kill();
      gsap.set(caretEl, { opacity: 1 });
      if (reduce) return;
      blinkTween = gsap.to(caretEl, {
        opacity: 0,
        duration: 0.1,
        ease: "power1.inOut",
        repeat: -1,
        yoyo: true,
        repeatDelay: 0.43,
        delay: 0.8,
      });
    }

    function placeChip(index, delay = 0) {
      const show = index < LENGTH && stage === "entry" && focused;
      if (!show) {
        if (chipShown) {
          gsap.to(chipEl, {
            opacity: 0,
            scale: 0.7,
            duration: 0.16,
            delay,
            ease: "power2.in",
            overwrite: "auto",
          });
        }
        chipShown = false;
        return;
      }
      const x = slotX(index) - CHIP / 2;
      if (!chipShown) {
        gsap.set(chipEl, { x });
        gsap.to(chipEl, {
          opacity: 1,
          scale: 1,
          duration: reduce ? 0.15 : 0.32,
          delay,
          ease: "back.out(2)",
          overwrite: "auto",
        });
      } else {
        gsap.to(chipEl, {
          x,
          opacity: 1,
          scale: 1,
          delay,
          overwrite: "auto",
          ...(reduce
            ? { duration: 0.12 }
            : { duration: settle(SPRINGS.chip), ease: springEase(SPRINGS.chip) }),
        });
      }
      chipShown = true;
      restartBlink();
    }

    function focusInput() {
      if (stage !== "entry") return;
      focused = true;
      inputEl.focus({ preventScroll: true });
      placeChip(code.length);
    }

    function finishFailure() {
      if (pendingFailure) {
        const start = pendingFailure;
        pendingFailure = null;
        start();
      }
      if (failTl) {
        const tl = failTl;
        failTl = null;
        tl.progress(1);
      }
      if (releaseTl) {
        const tl = releaseTl;
        releaseTl = null;
        tl.progress(1);
      }
    }

    function apply(raw, opts = {}) {
      if (stage !== "entry") return;
      const next = normalizeOtp(raw);
      if (inputEl.value !== next) inputEl.value = next;
      const prev = code;
      if (next === prev) return;
      finishFailure();

      let k = 0;
      while (k < prev.length && k < next.length && prev[k] === next[k]) k++;
      for (let i = prev.length - 1; i >= k; i--) liftOut(fold, i);

      const wasSet = setHalves;
      const keep = [0, 1].map(
        (s) =>
          wasSet[s] &&
          next.length >= (s + 1) * GROUP &&
          k >= (s + 1) * GROUP
      );
      for (const s of [0, 1]) {
        if (wasSet[s] && !keep[s]) track(unsetHalf(fold, s, keep[1 - s]));
      }
      setHalves = keep;

      const step = opts.cascade ? 0.06 : 0;
      for (let i = k; i < next.length; i++) {
        track(dropIn(fold, i, next[i], (i - k) * step, reduce));
      }
      for (const s of [0, 1]) {
        const last = (s + 1) * GROUP - 1;
        if (!setHalves[s] && next.length > last) {
          const delay = Math.max(0, last - k) * step;
          setHalves[s] = true;
          track(setHalf(fold, s, { delay, tease: !reduce }));
          if (s === 1) {
            busyUntil = Math.max(
              busyUntil,
              now() + delay + (reduce ? 0.24 : 0.74)
            );
          }
        }
      }

      code = next;
      setNotice("none");
      placeChip(next.length, Math.max(0, next.length - 1 - k) * step);
      if (next.length === LENGTH) void submit();
    }

    async function submit() {
      const current = code;
      if (current.length < LENGTH || stage !== "entry") return;
      const myRun = ++run;
      stage = "checking";
      syncControls();
      setNotice("checking");
      srEl.textContent = "Checking verification code";
      placeChip(LENGTH);
      blinkTween?.kill();

      let answered = false;
      let notches = 0;
      let winding = null;
      const joinAt = Math.max(now(), busyUntil);
      const earliestAnswer = joinAt + 0.28 + NOTCH;

      const wind = () => {
        if (myRun !== run || (answered && notches > 0)) return;
        notches++;
        winding = track(notch(fold, notches, reduce));
        at(now() + NOTCH, wind);
      };
      const stopWinding = () => {
        winding?.kill();
        winding = null;
      };

      at(joinAt, () => {
        if (myRun !== run) return;
        track(joinArms(fold, reduce));
        at(now() + 0.28, wind);
      });

      let result = null;
      let networkError = false;
      try {
        result = await cfg.onVerify(current);
      } catch (err) {
        if (err && err.isNetwork) networkError = true;
        else result = { ok: false, message: err?.message || "Invalid verification code." };
      }

      if (myRun !== run) return;
      answered = true;
      const showAt = Math.max(now(), earliestAnswer);

      if (networkError || !result) {
        at(showAt, () => {
          if (myRun !== run) return;
          stopWinding();
          releaseTl = track(release(fold, reduce));
          stage = "entry";
          syncControls();
          setNotice("offline");
          srEl.textContent = "Couldn't check the code. Try again.";
        });
        return;
      }

      try {
        cfg.onResult?.(result);
      } catch (err) {
        console.error(err);
      }
      if (myRun !== run) return;

      if (result.ok) {
        stage = "verified";
        syncControls();
        srEl.textContent = "Code verified";
        at(showAt, () => {
          if (myRun !== run) return;
          stopWinding();
          setNotice("none");
          track(
            success(
              fold,
              {
                onSeat: () => {
                  if (!reduce) {
                    gsap
                      .timeline()
                      .to(cardEl, { y: 1.5, duration: 0.1, ease: "power2.out" })
                      .to(cardEl, {
                        y: 0,
                        duration: settle(SPRINGS.rise),
                        ease: springEase(SPRINGS.rise),
                      });
                  }
                },
                onText: () => setHeader(true),
                onActions: () => showDoneRow(true),
                onDone: () => {
                  if (keyboardUsed) continueBtn.focus({ preventScroll: true });
                  cfg.onVerified?.(current, result);
                },
              },
              reduce
            )
          );
        });
        return;
      }

      const locked = Boolean(result.locked);
      const errMsg = result.message || "Invalid verification code.";
      code = "";
      inputEl.value = "";
      setHalves = [false, false];
      srEl.textContent = errMsg;

      const start = () => {
        if (myRun !== run) return;
        pendingFailure = null;
        stopWinding();
        stage = locked ? "locked" : "entry";
        syncControls();
        setNotice(locked ? "locked" : "wrong", { message: errMsg });
        if (locked) {
          dimTween = track(
            gsap.to(fieldEl, { opacity: 0.4, duration: 0.4, delay: 1.7 })
          );
        }
        failTl = track(
          failure(
            fold,
            {
              onEvidence: () => {
                if (!locked) {
                  setNotice("evidence", { code: current, message: errMsg });
                }
              },
              onReady: () => {
                failTl = null;
                if (!locked) focusInput();
              },
            },
            reduce
          )
        );
      };
      pendingFailure = start;
      at(showAt, () => {
        if (pendingFailure === start) start();
      });
    }

    function setCooldown(seconds) {
      const s = Math.max(0, Math.ceil(Number(seconds) || 0));
      deadline = Date.now() + s * 1000;
      secondsLeft = s;
      syncControls();
    }

    const countdownInterval = global.setInterval(() => {
      const nextLeft = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      if (nextLeft !== secondsLeft) {
        secondsLeft = nextLeft;
        syncControls();
      }
    }, 200);

    async function doResend() {
      if (
        sending ||
        secondsLeft > 0 ||
        stage === "verified" ||
        stage === "checking"
      ) {
        return;
      }
      sending = true;
      syncControls();
      const myRun = run;
      setNotice("sending");
      let ok = true;
      let errMsg = "";
      try {
        await cfg.onResend();
      } catch (err) {
        ok = false;
        errMsg = err?.message || "";
      } finally {
        sending = false;
      }
      if (myRun !== run) {
        if (ok) setCooldown(cfg.resendAfter);
        return;
      }
      if (!ok) {
        syncControls();
        setNotice("resendFailed", { message: errMsg });
        srEl.textContent = errMsg || "Couldn't send a new code.";
        return;
      }
      setCooldown(cfg.resendAfter);
      setNotice("sent");
      srEl.textContent = "New verification code sent";
      if (stage === "locked") {
        dimTween?.kill();
        dimTween = null;
        gsap.to(fieldEl, { opacity: 1, duration: 0.3, overwrite: "auto" });
        stage = "entry";
        syncControls();
        focusInput();
      }
    }

    function reset(nextOpts = {}) {
      if (typeof nextOpts.destination === "string") cfg.destination = nextOpts.destination;
      if (typeof nextOpts.title === "string") cfg.title = nextOpts.title;
      if (typeof nextOpts.verifiedTitle === "string") cfg.verifiedTitle = nextOpts.verifiedTitle;
      if (typeof nextOpts.verifiedSubtitle === "string") cfg.verifiedSubtitle = nextOpts.verifiedSubtitle;
      if (typeof nextOpts.continueLabel === "string") {
        cfg.continueLabel = nextOpts.continueLabel;
        continueLabelEl.textContent = cfg.continueLabel;
      }
      if (typeof nextOpts.resendAfter === "number") cfg.resendAfter = nextOpts.resendAfter;

      run++;
      live.forEach((a) => a.kill());
      live = [];
      failTl = null;
      releaseTl = null;
      dimTween = null;
      pendingFailure = null;
      blinkTween?.kill();
      fold.rest();
      gsap.set(cardEl, { y: 0 });
      gsap.set(fieldEl, { opacity: 1 });
      gsap.set(chipEl, { x: slotX(0) - CHIP / 2, opacity: 0, scale: 0.6 });
      chipShown = false;
      setHalves = [false, false];
      busyUntil = 0;
      code = "";
      inputEl.value = "";
      stage = "entry";
      showDoneRow(false);
      setHeader(false);
      setNotice("none");
      srEl.textContent = "";
      setCooldown(
        typeof nextOpts.cooldownSeconds === "number"
          ? nextOpts.cooldownSeconds
          : cfg.resendAfter
      );
      syncControls();
      if (nextOpts.focus !== false) {
        global.requestAnimationFrame(() => focusInput());
      }
    }

    fieldEl.addEventListener("pointerdown", () => {
      focused = true;
      placeChip(code.length);
    });
    inputEl.addEventListener("focus", () => {
      focused = true;
      placeChip(code.length);
    });
    inputEl.addEventListener("blur", () => {
      focused = false;
      placeChip(code.length);
    });
    inputEl.addEventListener("input", (e) => apply(e.target.value));
    inputEl.addEventListener("paste", (e) => {
      e.preventDefault();
      const text = (e.clipboardData || global.clipboardData)?.getData("text") || "";
      const extracted = extractCode(text);
      if (!focused) focusInput();
      apply(extracted.length >= LENGTH ? extracted : code + extracted, {
        cascade: true,
      });
    });
    inputEl.addEventListener("keydown", (e) => {
      keyboardUsed = true;
      if (e.key === "Enter") void submit();
    });
    inputEl.addEventListener("select", () => {
      const end = inputEl.value.length;
      if (inputEl.selectionStart !== end || inputEl.selectionEnd !== end) {
        inputEl.setSelectionRange(end, end);
      }
    });

    pasteBtn.addEventListener("click", async () => {
      try {
        const text = await navigator.clipboard.readText();
        const extracted = extractCode(text);
        if (!focused) focusInput();
        apply(extracted.length >= LENGTH ? extracted : code + extracted, {
          cascade: true,
        });
      } catch {
        focusInput();
      }
    });
    resendBtn.addEventListener("click", () => void doResend());
    continueBtn.addEventListener("click", () => {
      if (cfg.onContinue) cfg.onContinue();
      else reset();
    });

    setHeader(false);
    setNotice("none");
    setCooldown(
      typeof options.cooldownSeconds === "number"
        ? options.cooldownSeconds
        : cfg.resendAfter
    );

    return {
      focus: focusInput,
      reset,
      setCooldown,
      paste: (text) => {
        const extracted = extractCode(text);
        if (!focused) focusInput();
        apply(extracted.length >= LENGTH ? extracted : code + extracted, {
          cascade: true,
        });
      },
      destroy: () => {
        run++;
        global.clearInterval(countdownInterval);
        live.forEach((a) => a.kill());
        blinkTween?.kill();
        fold.destroy();
      },
    };
  }

  global.BeevolveOtpTwofold = { mount, extractCode, normalizeOtp };
})(window);
