const hashStr = (s: string) => {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
};

const mulberry = (seed: number) => {
  let a = seed;
  return () => {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
};

/** 手绘感矩形路径（每边轻微抖动，确定性种子） */
export const roughRectPath = (
  w: number,
  h: number,
  seed: string | number,
  j = 1.8,
) => {
  const rnd = mulberry(hashStr(String(seed)));
  const jit = () => (rnd() - 0.5) * 2 * j;
  const pts = [
    { x: jit(), y: jit() },
    { x: w + jit(), y: jit() },
    { x: w + jit(), y: h + jit() },
    { x: jit(), y: h + jit() },
  ];
  const seg = (a: { x: number; y: number }, b: { x: number; y: number }) => {
    const mx = (a.x + b.x) / 2 + jit() * 1.5;
    const my = (a.y + b.y) / 2 + jit() * 1.5;
    return `Q ${mx.toFixed(1)} ${my.toFixed(1)} ${b.x.toFixed(1)} ${b.y.toFixed(1)}`;
  };
  return (
    `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)} ` +
    `${seg(pts[0], pts[1])} ${seg(pts[1], pts[2])} ` +
    `${seg(pts[2], pts[3])} ${seg(pts[3], pts[0])} Z`
  );
};

/** 手绘感连线（轻微弯曲） */
export const roughCurve = (
  x1: number,
  y1: number,
  x2: number,
  y2: number,
  seed: string | number,
  bend = 6,
) => {
  const rnd = mulberry(hashStr(String(seed)));
  const dx = x2 - x1;
  const dy = y2 - y1;
  const len = Math.hypot(dx, dy) || 1;
  const nx = -dy / len;
  const ny = dx / len;
  const off = (rnd() - 0.5) * 2 * bend;
  const cx = (x1 + x2) / 2 + nx * off;
  const cy = (y1 + y2) / 2 + ny * off;
  return { d: `M ${x1} ${y1} Q ${cx.toFixed(1)} ${cy.toFixed(1)} ${x2} ${y2}` };
};

export const arrowHeadPath = (
  x1: number,
  y1: number,
  x2: number,
  y2: number,
  size = 15,
) => {
  const ang = Math.atan2(y2 - y1, x2 - x1);
  const a1 = ang + Math.PI - 0.42;
  const a2 = ang + Math.PI + 0.42;
  const p1 = { x: x2 + Math.cos(a1) * size, y: y2 + Math.sin(a1) * size };
  const p2 = { x: x2 + Math.cos(a2) * size, y: y2 + Math.sin(a2) * size };
  return `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} L ${x2} ${y2} L ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
};
