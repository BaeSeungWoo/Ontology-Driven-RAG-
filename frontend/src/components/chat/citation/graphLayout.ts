import type { GraphNode, GraphEdge } from "@/services/knowledgeGraphApi";

export type Point = { x: number; y: number };

/** Place document branches in weighted sectors around the question, with room for each mark and caption. */
export function evidenceLayout(nodes: GraphNode[], edges: GraphEdge[], width: number, height: number) {
  const root = nodes.find(n => n.kind === "query")!;
  const documents = nodes.filter(n => n.kind === "document");
  const containment = edges.filter(e => e.kind === "contains");
  const provenance = edges.filter(e => e.kind === "provenance");
  const owner = new Map<string, string>();
  for (const edge of provenance) if (!owner.has(edge.target)) owner.set(edge.target, edge.source);
  for (const edge of edges) {
    if (edge.kind !== "relation" || owner.has(edge.target)) continue;
    const source = owner.get(edge.source);
    if (source) owner.set(edge.target, source);
  }
  const branches = documents.map(doc => {
    const families = containment.filter(e => e.source === doc.id).map(({ target: source }) => {
      const entities = [...owner].filter(([, host]) => host === source).map(([entity]) => entity);
      return { source, entities, weight: 1 + entities.length };
    });
    return { doc, families, weight: families.reduce((n, family) => n + family.weight, 1) };
  });
  const fullTurn = 2 * Math.PI;
  const total = branches.reduce((n, branch) => n + branch.weight, 0);
  const targets: { id: string; x: number; y: number }[] = [];
  function target(id: string, angle: number, radius: number) {
    targets.push({ id, x: Math.cos(angle) * radius, y: Math.sin(angle) * radius });
  }
  let angle = -Math.PI / 2;
  for (const branch of branches) {
    const span = fullTurn * branch.weight / total;
    target(branch.doc.id, angle + span / 2, 0.47);
    let familyStart = angle + span * 0.06;
    for (const family of branch.families) {
      const arc = span * 0.88 * family.weight / (branch.weight - 1);
      const mid = familyStart + arc / 2;
      target(family.source, mid, family.entities.length ? 0.77 : 1.02);
      family.entities.forEach((id, i) => {
        const offset = (i + 0.5) / family.entities.length - 0.5;
        target(id, mid + offset * arc, 1.16);
      });
      familyStart += arc;
    }
    angle += span;
  }

  // Snap sector targets to disjoint caption-sized slots. A denser graph scales uniformly to fit the viewport.
  const odd = (n: number) => Math.max(3, 2 * Math.floor((n - 1) / 2) + 1);
  let cols = odd(width / 115), rows = odd(1 + (height - 110) / 80);
  const scaleFor = (c: number, r: number) => Math.min(width / (c * 80), height / ((r - 1) * 76 + 110));
  while (cols * rows <= targets.length) {
    if (scaleFor(cols + 2, rows) >= scaleFor(cols, rows + 2)) cols += 2;
    else rows += 2;
  }
  const fit = Math.min(1, scaleFor(cols, rows));
  const captionWidth = Math.min(144, width / (fit * cols) - 6);
  const rx = (width / fit - captionWidth) / 2 - 3;
  const ry = height / (2 * fit) - 55;
  const slots: Point[] = [];
  for (let row = 0; row < rows; row++) {
    for (let col = 0; col < cols; col++) {
      if (2 * col + 1 !== cols || 2 * row + 1 !== rows) {
        slots.push({ x: 2 * col / (cols - 1) - 1, y: 2 * row / (rows - 1) - 1 });
      }
    }
  }
  const cost = (p: Point, q: Point) => (p.x - q.x) ** 2 + (p.y - q.y) ** 2;
  // Assign the closest slot, then exchange neighboring branches' choices if both fit better together.
  const assigned = targets.map(p => {
    let best = 0;
    for (let i = 1; i < slots.length; i++) if (cost(p, slots[i]) < cost(p, slots[best])) best = i;
    return slots.splice(best, 1)[0];
  });
  for (let i = 0; i < targets.length; i++) {
    for (let j = i + 1; j < targets.length; j++) {
      if (cost(targets[i], assigned[j]) + cost(targets[j], assigned[i]) + 0.0001
          < cost(targets[i], assigned[i]) + cost(targets[j], assigned[j])) {
        [assigned[i], assigned[j]] = [assigned[j], assigned[i]];
      }
    }
  }
  const positions = new Map<string, Point>([[root.id, { x: 0, y: 0 }]]);
  targets.forEach((p, i) => positions.set(p.id, { x: assigned[i].x * rx, y: assigned[i].y * ry }));
  return { positions, fit, captionWidth, previewHeight: undefined };
}

type Box = { left: number; right: number; top: number; bottom: number };
type RelationRouting = { obstacles: Box[]; labelWidth: number; bounds?: Box; bilingual?: boolean };

function labelOverlap(label: Point, { obstacles, labelWidth, bounds, bilingual }: RelationRouting) {
  const left = label.x - labelWidth / 2 - 3, right = label.x + labelWidth / 2 + 3;
  const top = label.y - 13, bottom = label.y + (bilingual ? 17 : 4);
  if (bounds && (left < bounds.left || right > bounds.right || top < bounds.top || bottom > bounds.bottom)) return Infinity;
  return obstacles.reduce((area, box) => area
    + Math.max(0, Math.min(right, box.right) - Math.max(left, box.left))
    * Math.max(0, Math.min(bottom, box.bottom) - Math.max(top, box.top)), 0);
}

export function relationPath(from: Point, to: Point, lane: number, selfLoop: boolean, routing?: RelationRouting) {
  const dx = to.x - from.x, dy = to.y - from.y;
  const distance = Math.hypot(dx, dy);
  if (selfLoop || distance === 0) {
    const span = 30 + Math.abs(lane) * 16;
    const direction = routing?.bounds && from.y - span * 1.5 - 14 < routing.bounds.top ? 1 : -1;
    const top = from.y + direction * span * 1.5;
    const shoulder = from.y + direction * 10;
    return {
      path: `M ${from.x - 11} ${shoulder} C ${from.x - span} ${top}, ${from.x + span} ${top}, ${from.x + 11} ${shoulder}`,
      label: { x: from.x, y: (shoulder + 3 * top) / 4 - 4 },
    };
  }
  // Each lane bends along the perpendicular to the directed edge.
  let best = { path: "", label: from };
  let leastOverlap = Infinity;
  let lowestCost = Infinity;
  const offsets = routing ? [0, 32, -32, 72, -72, 144, -144, 216, -216] : [0];
  // Adjacent nodes at the edge of a dense grid may have no free space directly between them.
  const shifts = routing?.bilingual ? [0, -80, 80, -160, 160, -240, 240] : [0];
  for (const [offset, shift] of shifts.flatMap(shift => offsets.map(offset => [offset, shift]))) {
    if (shift && leastOverlap === 0) break;
    const bend = lane * 42 + offset;
    if (shift && !bend) continue;
    const control = {
      x: (from.x + to.x) / 2 + (dx * shift - dy * bend) / distance,
      y: (from.y + to.y) / 2 + (dy * shift + dx * bend) / distance,
    };
    const trim = (p: Point) => {
      const r = Math.min(15, distance / 3) / Math.hypot(control.x - p.x, control.y - p.y);
      return { x: p.x + r * (control.x - p.x), y: p.y + r * (control.y - p.y) };
    };
    const start = trim(from), end = trim(to);
    const path = `M ${start.x} ${start.y} Q ${control.x} ${control.y}, ${end.x} ${end.y}`;
    const samples = [0.5, 0.32, 0.68, 0.22, 0.78].map(t => {
      const u = 1 - t;
      return {
        x: u * u * start.x + 2 * u * t * control.x + t * t * end.x,
        y: u * u * start.y + 2 * u * t * control.y + t * t * end.y,
      };
    });
    const crossings = routing ? samples.filter(p => routing.obstacles.some(box =>
      p.x >= box.left && p.x <= box.right && p.y >= box.top && p.y <= box.bottom)).length : 0;
    for (const [i, point] of samples.entries()) {
      const label = { x: point.x, y: point.y - 4 };
      // Prefer a clear label, then a clear path. Ties favor a shorter, centered curve.
      const overlap = routing ? labelOverlap(label, routing) : 0;
      const cost = 8 * crossings + (Math.abs(offset) + Math.abs(shift)) / 96 + i / 8;
      if (overlap < leastOverlap || (overlap === leastOverlap && cost < lowestCost)) {
        best = { path, label };
        leastOverlap = overlap;
        lowestCost = cost;
        if (overlap === 0 && cost === 0) return best;
      }
    }
  }
  return best;
}

export function graphLayout(nodes: GraphNode[], edges: GraphEdge[], width: number, height: number, preview = false) {
  const positions = new Map<string, Point>();
  const center = nodes.find(node => node.kind === "query") ?? nodes[0];
  if (!center) return { positions, fit: 1 };
  const neighbors = new Map(nodes.map(node => [node.id, [] as string[]]));
  for (const edge of edges) {
    neighbors.get(edge.source)?.push(edge.target);
    neighbors.get(edge.target)?.push(edge.source);
  }
  const parents = new Map<string, string>([[center.id, center.id]]);
  const rings = [[center.id]];
  for (const ring of rings) {
    const next: string[] = [];
    for (const id of ring) {
      for (const neighbor of neighbors.get(id) ?? []) {
        if (parents.has(neighbor)) continue;
        parents.set(neighbor, id);
        next.push(neighbor);
      }
    }
    if (next.length) rings.push(next);
  }
  const disconnected = nodes.filter(n => !parents.has(n.id)).map(n => n.id);
  if (disconnected.length) rings.push(disconnected);
  positions.set(center.id, { x: 0, y: 0 });
  const angles = new Map<string, number>();
  // Preview height follows the labels, so lay out its rings independently of the measured height.
  const ry = Math.max(70, (preview ? Math.min(width, 320) : height) / 2 - 48);
  const rx = Math.max(80, width / 2 - 72);
  rings.slice(1).forEach((ring, index) => {
    const step = 2 * Math.PI / ring.length;
    let dx = 0, dy = 0;
    ring.forEach((id, i) => {
      const angle = angles.get(parents.get(id) ?? "");
      if (angle === undefined) return;
      dx += Math.cos(angle - i * step);
      dy += Math.sin(angle - i * step);
    });
    const start = Math.hypot(dx, dy) > 0.001 ? Math.atan2(dy, dx) : preview && ring.length <= 2 ? 0 : -Math.PI / 2;
    const fraction = (index + 1) / (rings.length - 1);
    ring.forEach((id, i) => {
      const angle = start + i * step;
      angles.set(id, angle);
      positions.set(id, { x: Math.cos(angle) * rx * fraction, y: Math.sin(angle) * ry * fraction });
    });
  });

  // Reserve space for the mark and its two-line caption while keeping the question centered.
  const boxes = nodes.map(n => ({
    point: positions.get(n.id)!, fixed: n === center,
    width: n.kind === "entity" && !n.fact ? 20 : Math.min(128, Math.max(60, Array.from(n.label).length * 12)),
    height: n.kind === "entity" && !n.fact ? 20 : 72,
  }));
  for (let pass = 0; pass < 160; pass++) {
    let moved = false;
    boxes.forEach((a, i) => {
      for (const b of boxes.slice(i + 1)) {
        const dx = b.point.x - a.point.x, dy = b.point.y - a.point.y;
        const ox = (a.width + b.width) / 2 + 12 - Math.abs(dx);
        const oy = (a.height + b.height) / 2 + 8 - Math.abs(dy);
        if (ox <= 0 || oy <= 0) continue;
        const axis = ox < oy ? "x" : "y";
        const shift = Math.sign((ox < oy ? dx : dy) || 1) * (Math.min(ox, oy) + 0.4);
        if (!a.fixed) a.point[axis] -= b.fixed ? shift : shift / 2;
        if (!b.fixed) b.point[axis] += a.fixed ? shift : shift / 2;
        moved = true;
      }
    });
    if (!moved) break;
  }
  if (preview) {
    const left = Math.min(...boxes.map(b => b.point.x - b.width / 2));
    const right = Math.max(...boxes.map(b => b.point.x + b.width / 2));
    const top = Math.min(...boxes.map(b => b.point.y - 20));
    const bottom = Math.max(...boxes.map(b => b.point.y + 56));
    const fit = Math.min(1.15, (width - 12) / (right - left));
    for (const point of positions.values()) {
      point.x -= (left + right) / 2;
      point.y -= (top + bottom) / 2;
    }
    return { positions, fit, previewHeight: Math.ceil((bottom - top) * fit + 20) };
  }
  const maxX = Math.max(...boxes.map(b => Math.abs(b.point.x) + b.width / 2));
  const maxY = Math.max(...boxes.map(b => Math.max(20 - b.point.y, b.point.y + 56)));
  return { positions, fit: Math.min(1, (width / 2 - 8) / maxX, (height / 2 - 8) / maxY) };
}
