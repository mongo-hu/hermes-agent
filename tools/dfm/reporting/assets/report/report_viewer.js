/* Single-instance offline 3D viewer with Hermes dfm-viewer parity (Spec Rev-4 1.8, 3.1, 3.2, 5.2, 5.3, 5.5). */
(() => {
  "use strict";
  const list = value => Array.isArray(value) ? value : [];
  const number = value => String(value).padStart(2, "0");
  const node = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = String(text); return n; };
  const states = { fail: "有未通过", indeterminate: "有未完成", incomplete: "有未完成", pass: "已通过", not_applicable: "本次不适用", unsupported: "平台暂不支持", ref: "同属另一类别" };
  const evalLabels = { fail: "未通过", indeterminate: "无法判定", pass: "通过", not_applicable: "不适用" };
  const stateKeys = ["fail", "indeterminate", "pass", "not_applicable"];

  // Hermes standard views & default camera pose (from front-right-top (1.25, -1.55, 1.05), Z-up, right-handed).
  const STD_VIEWS = [
    ["front", "前视"], ["back", "后视"], ["left", "左视"], ["right", "右视"],
    ["top", "上视"], ["bottom", "下视"], ["iso", "等轴测"]
  ];
  const HERMES_ISO_RAW = [1.25, -1.55, 1.05];
  const HERMES_ISO_U = [0.778498944161523, 0.6278217291625185, 0];
  const HERMES_ISO_V = [-0.2928388961599716, 0.3631202312383648, 0.8845526468382397];

  // Hermes dfm-view-gestures constants & radial sector layout.
  const VIEW_DRAG_THRESHOLD = 8;
  const VIEW_CANCEL_RADIUS = 32;
  const VIEW_MENU_RADIUS = 144;
  const MIN_MENU_RADIUS = 112;
  const VIEW_COMMAND_SECTORS = [
    { command: "up", label: "上视", angle: 0, start: -45, end: 22.5, face: "top" },
    { command: "align", label: "摆正视图", angle: 45, start: 22.5, end: 67.5 },
    { command: "right", label: "右视", angle: 90, start: 67.5, end: 135, face: "right" },
    { command: "down", label: "下视", angle: 180, start: 135, end: 202.5, face: "bottom" },
    { command: "fit", label: "适合窗口", angle: 225, start: 202.5, end: 247.5 },
    { command: "left", label: "左视", angle: 270, start: 247.5, end: 315, face: "left" }
  ];
  const CUBE_FACES = [
    ["front", "−Y"], ["back", "+Y"], ["top", "+Z"],
    ["bottom", "−Z"], ["left", "−X"], ["right", "+X"]
  ];

  let installation = null;

  function viewGestureStarted(origin, pointer) {
    return Math.hypot(pointer.x - origin.x, pointer.y - origin.y) >= VIEW_DRAG_THRESHOLD;
  }
  function viewCommandAtPoint(pointer, center) {
    const dx = pointer.x - center.x, dy = pointer.y - center.y;
    if (!Number.isFinite(dx) || !Number.isFinite(dy) || Math.hypot(dx, dy) <= VIEW_CANCEL_RADIUS) return null;
    const angle = (Math.atan2(dx, -dy) * 180 / Math.PI + 360) % 360;
    return VIEW_COMMAND_SECTORS.find(s => (angle - s.start + 360) % 360 < s.end - s.start)?.command ?? null;
  }
  function placeViewMenu(origin, bounds) {
    const padding = 8;
    const radius = Math.min(VIEW_MENU_RADIUS, (bounds.right - bounds.left) / 2 - padding, (bounds.bottom - bounds.top) / 2 - padding);
    if (![origin.x, origin.y, bounds.left, bounds.top, bounds.right, bounds.bottom].every(Number.isFinite) || radius < MIN_MENU_RADIUS) return null;
    return {
      position: {
        x: Math.max(bounds.left + radius + padding, Math.min(origin.x, bounds.right - radius - padding)),
        y: Math.max(bounds.top + radius + padding, Math.min(origin.y, bounds.bottom - radius - padding))
      },
      radius
    };
  }
  function compassCubeTransform(q) {
    const len = Math.hypot(q.x, q.y, q.z, q.w);
    if (!Number.isFinite(len) || len === 0) return "none";
    const x = q.x / len, y = q.y / len, z = q.z / len, w = q.w / len;
    const r11 = 1 - 2 * (y * y + z * z), r12 = 2 * (x * y - z * w), r13 = 2 * (x * z + y * w);
    const r21 = 2 * (x * y + z * w), r22 = 1 - 2 * (x * x + z * z), r23 = 2 * (y * z - x * w);
    const r31 = 2 * (x * z - y * w), r32 = 2 * (y * z + x * w), r33 = 1 - 2 * (x * x + y * y);
    const m = [r11, -r12, r13, 0, -r31, r32, -r33, 0, -r21, r22, -r23, 0, 0, 0, 0, 1];
    return `matrix3d(${m.map(v => Number(v.toFixed(10))).join(",")})`;
  }
  function radialPoint(angle, radius) {
    const rad = angle * Math.PI / 180;
    return { x: 50 + Math.sin(rad) * radius, y: 50 - Math.cos(rad) * radius };
  }
  function buildViewCubeEl(face, labels = false) {
    const space = node("span", "dfm-view-cube-space");
    space.setAttribute("aria-hidden", "true");
    if (face) space.dataset.face = face;
    const cube = node("span", "dfm-view-cube");
    for (const [side, text] of CUBE_FACES) {
      cube.append(node("span", `dfm-view-cube-face dfm-view-cube-${side}`, labels ? text : ""));
    }
    space.append(cube);
    return { space, cube };
  }
  function makeToolSvg(kind) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("width", "22"); svg.setAttribute("height", "22"); svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none"); svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.8"); svg.setAttribute("stroke-linecap", "round"); svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    const addPath = d => { const p = document.createElementNS(ns, "path"); p.setAttribute("d", d); svg.append(p); };
    if (kind === "align") {
      addPath("M4 13v.01"); addPath("M4 16v.01"); addPath("M4 19v.01");
      addPath("M4 7v.01"); addPath("M4 10v.01"); addPath("M4 4v.01");
      addPath("M10 19h10"); addPath("M17 16l3 3l-3 3");
    } else {
      addPath("M4 8v-2a2 2 0 0 1 2 -2h2"); addPath("M4 16v2a2 2 0 0 0 2 2h2");
      addPath("M16 4h2a2 2 0 0 1 2 2v2"); addPath("M16 20h2a2 2 0 0 0 2 -2v-2");
    }
    return svg;
  }

  /* Hermes dfm-viewer-camera helpers */
  function standardCameraPose(view) {
    switch (view) {
      case "up": case "top": return { direction: new THREE.Vector3(0, 0, 1), up: new THREE.Vector3(0, 1, 0) };
      case "down": case "bottom": return { direction: new THREE.Vector3(0, 0, -1), up: new THREE.Vector3(0, -1, 0) };
      case "left": return { direction: new THREE.Vector3(-1, 0, 0), up: new THREE.Vector3(0, 0, 1) };
      case "right": return { direction: new THREE.Vector3(1, 0, 0), up: new THREE.Vector3(0, 0, 1) };
      case "front": return { direction: new THREE.Vector3(0, -1, 0), up: new THREE.Vector3(0, 0, 1) };
      case "back": return { direction: new THREE.Vector3(0, 1, 0), up: new THREE.Vector3(0, 0, 1) };
      default: return { direction: new THREE.Vector3(...HERMES_ISO_RAW).normalize(), up: new THREE.Vector3(0, 0, 1) };
    }
  }
  function orthographicCameraOrientation(camera) {
    const rotation = camera.getWorldQuaternion(new THREE.Quaternion());
    return {
      direction: new THREE.Vector3(0, 0, 1).applyQuaternion(rotation),
      up: new THREE.Vector3(0, 1, 0).applyQuaternion(rotation)
    };
  }
  function nearestStandardPose(camera) {
    const views = ["up", "down", "left", "right", "front", "back"];
    const current = orthographicCameraOrientation(camera);
    let nearest = standardCameraPose(views[0]);
    for (const v of views.slice(1)) {
      const candidate = standardCameraPose(v);
      if (candidate.direction.dot(current.direction) > nearest.direction.dot(current.direction) + 1e-10) nearest = candidate;
    }
    const right = nearest.up.clone().cross(nearest.direction);
    const rolls = [nearest.up, right, nearest.up.clone().negate(), right.clone().negate()];
    let up = rolls[0];
    for (const candidate of rolls.slice(1)) {
      if (candidate.dot(current.up) > up.dot(current.up) + 1e-10) up = candidate;
    }
    return { direction: nearest.direction, up: up.clone() };
  }
  function boxCorners(bounds) {
    const out = [];
    for (const x of [bounds.min.x, bounds.max.x]) {
      for (const y of [bounds.min.y, bounds.max.y]) {
        for (const z of [bounds.min.z, bounds.max.z]) out.push(new THREE.Vector3(x, y, z));
      }
    }
    return out;
  }
  function orthographicVisibleHeight(bounds, orientation, aspect, padding = 1.12) {
    if (bounds.isEmpty()) return 0;
    const direction = orientation.direction.clone().normalize();
    let right = orientation.up.clone().cross(direction);
    if (right.lengthSq() < 1e-8) right = new THREE.Vector3(0, 1, 0).cross(direction);
    right.normalize();
    const up = direction.clone().cross(right).normalize();
    const center = bounds.getCenter(new THREE.Vector3());
    let halfWidth = 0, halfHeight = 0;
    for (const corner of boxCorners(bounds)) {
      corner.sub(center);
      halfWidth = Math.max(halfWidth, Math.abs(corner.dot(right)));
      halfHeight = Math.max(halfHeight, Math.abs(corner.dot(up)));
    }
    return Math.max(halfHeight * 2, halfWidth * 2 / Math.max(aspect, 1e-6), 1e-6) * Math.max(padding, 1);
  }
  function setOrthographicVisibleHeight(camera, visibleHeight) {
    camera.zoom = Math.max(camera.top - camera.bottom, 1e-9) / Math.max(visibleHeight, 1e-9);
    camera.updateProjectionMatrix();
  }
  function resizeOrthographicCamera(camera, aspect) {
    const halfHeight = Math.max((camera.top - camera.bottom) / 2, 1e-9);
    const center = (camera.left + camera.right) / 2;
    const halfWidth = halfHeight * Math.max(aspect, 1e-6);
    camera.left = center - halfWidth;
    camera.right = center + halfWidth;
    camera.updateProjectionMatrix();
  }
  function updateOrthographicClipping(camera, bounds) {
    if (!bounds || bounds.isEmpty()) return;
    const forward = camera.getWorldDirection(new THREE.Vector3());
    const depths = boxCorners(bounds).map(corner => corner.sub(camera.position).dot(forward));
    let nearest = Math.min(...depths), farthest = Math.max(...depths);
    const margin = Math.max(bounds.getSize(new THREE.Vector3()).length() * 0.01, 1e-5);
    if (nearest < margin) {
      const retreat = margin - nearest;
      camera.position.addScaledVector(forward, -retreat);
      nearest += retreat; farthest += retreat;
      camera.updateMatrixWorld();
    }
    camera.near = Math.max(nearest - margin / 2, margin / 100);
    camera.far = Math.max(farthest + margin, camera.near + margin);
    camera.updateProjectionMatrix();
  }

  /* Hermes dfm-camera-controls (TrackballControls + 1:1 pan + cursor-centered wheel zoom) */
  function resizeDfmCameraControls(controls, camera, element) {
    if (!controls || !camera || !element) return;
    const width = Math.max(element.clientWidth, 1);
    const height = Math.max(element.clientHeight, 1);
    const distance = Math.max(camera.position.distanceTo(controls.target), 1e-9);
    controls.panSpeed = width / distance;
    controls.rotateSpeed = Math.PI * width / height;
    controls.handleResize();
  }

  function createDfmCameraControls(camera, element, target, shouldHandleWheel, onInteract) {
    const position = camera.position.clone();
    const rotation = camera.quaternion.clone();
    camera.up.set(0, 1, 0).applyQuaternion(rotation).normalize();

    // Capture-phase gate: on embedded hosts (cover/overview), plain wheel scrolls the page;
    // pinch / Ctrl+wheel zooms the model. In the 3D modal, all wheel events zoom the model.
    const wheelGate = event => {
      if (!shouldHandleWheel(event)) {
        event.stopImmediatePropagation();
      }
    };
    element.addEventListener("wheel", wheelGate, { capture: true, passive: true });

    const controls = new THREE.TrackballControls(camera, element);
    controls.target.copy(target);
    camera.position.copy(position);
    camera.quaternion.copy(rotation);
    camera.updateMatrixWorld();
    controls.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.PAN, RIGHT: null };
    controls.staticMoving = true;
    controls.keys = ["", "", ""];
    controls.minZoom = 0.001;
    controls.maxZoom = 1e6;

    const resize = () => resizeDfmCameraControls(controls, camera, element);
    const activePointers = new Set();
    const beginPointer = event => {
      if (controls.enabled && event.button !== 2) activePointers.add(event.pointerId);
    };
    const flushMovement = () => {
      if (controls.enabled) { controls.update(); onInteract?.(); }
    };
    const stopMovement = () => {
      element.removeEventListener("pointermove", flushMovement);
      element.removeEventListener("pointerup", finishPointer);
      element.removeEventListener("pointercancel", finishPointer);
      element.removeEventListener("lostpointercapture", finishPointer);
    };
    const finishPointer = event => {
      activePointers.delete(event.pointerId);
      if (activePointers.size === 0) stopMovement();
    };
    const endMovement = () => { if (activePointers.size === 0) stopMovement(); };
    const startMovement = () => {
      resize();
      element.addEventListener("pointermove", flushMovement);
      element.addEventListener("pointerup", finishPointer);
      element.addEventListener("pointercancel", finishPointer);
      element.addEventListener("lostpointercapture", finishPointer);
    };
    const zoomAtPointer = event => {
      if (!controls.enabled || controls.noZoom || !shouldHandleWheel(event)) return;
      const rect = element.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      const pointer = new THREE.Vector3(
        (event.clientX - rect.left) / rect.width * 2 - 1,
        1 - (event.clientY - rect.top) / rect.height * 2,
        0
      );
      camera.updateMatrixWorld();
      const anchor = pointer.clone().unproject(camera);
      const zoom = camera.zoom;
      controls.update();
      if (camera.zoom === zoom) return;
      camera.updateMatrixWorld();
      const offset = anchor.sub(pointer.unproject(camera));
      camera.position.add(offset);
      controls.target.add(offset);
      camera.updateMatrixWorld();
      onInteract?.();
    };

    resize();
    element.addEventListener("pointerdown", beginPointer);
    element.addEventListener("wheel", zoomAtPointer);
    controls.addEventListener("start", startMovement);
    controls.addEventListener("end", endMovement);
    const origDispose = controls.dispose.bind(controls);
    controls.dispose = () => {
      controls.removeEventListener("start", startMovement);
      controls.removeEventListener("end", endMovement);
      element.removeEventListener("pointerdown", beginPointer);
      element.removeEventListener("wheel", zoomAtPointer);
      element.removeEventListener("wheel", wheelGate, { capture: true });
      activePointers.clear();
      stopMovement();
      origDispose();
    };
    return controls;
  }

  /* Hermes dfm-canvas-menus (right-drag blank -> radial view menu; right-click model -> issue context menu) */
  function attachCanvasMenus(canvas, options) {
    let gesture = null, disposed = false;
    const point = event => { const r = canvas.getBoundingClientRect(); return { x: event.clientX - r.left, y: event.clientY - r.top }; };
    const inside = cur => { const r = canvas.getBoundingClientRect(); return cur.x >= 0 && cur.y >= 0 && cur.x < r.width && cur.y < r.height; };
    const cancel = () => {
      const id = gesture?.id;
      gesture = null;
      if (id !== undefined && canvas.hasPointerCapture?.(id)) {
        try { canvas.releasePointerCapture(id); } catch (_) {}
      }
      options.onMenu(null);
    };
    const down = event => {
      if (event.button !== 2) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      cancel();
      options.onStart();
      if (options.blocked()) return;
      gesture = { id: event.pointerId, origin: point(event), ...options.hitTest(event), dragging: false, menu: null };
      try { canvas.setPointerCapture?.(event.pointerId); } catch (_) {}
    };
    const move = event => {
      if (!gesture || event.pointerId !== gesture.id) return;
      if (!(event.buttons & 2)) { cancel(); return; }
      const current = point(event);
      if (!inside(current) || options.blocked()) { cancel(); return; }
      if (!viewGestureStarted(gesture.origin, current) && !gesture.dragging) return;
      gesture.dragging = true;
      if (gesture.model) return;
      if (!gesture.menu) {
        const r = canvas.getBoundingClientRect();
        const placed = placeViewMenu(gesture.origin, { left: 0, top: 0, right: r.width, bottom: r.height });
        if (!placed) { cancel(); return; }
        const shifted = Math.hypot(placed.position.x - gesture.origin.x, placed.position.y - gesture.origin.y) > 0.01;
        gesture.menu = { ...placed, activeCommand: null, needsCentering: shifted };
      }
      if (Math.hypot(current.x - gesture.menu.position.x, current.y - gesture.menu.position.y) <= VIEW_CANCEL_RADIUS) {
        gesture.menu.needsCentering = false;
      }
      gesture.menu.activeCommand = gesture.menu.needsCentering ? null : viewCommandAtPoint(current, gesture.menu.position);
      options.onMenu({ ...gesture.menu });
    };
    const up = event => {
      if (event.button !== 2 || !gesture || event.pointerId !== gesture.id) return;
      const current = point(event);
      const finished = gesture;
      cancel();
      if (options.blocked() || !inside(current)) return;
      if (finished.dragging || viewGestureStarted(finished.origin, current)) {
        const command = finished.menu && !finished.menu.needsCentering ? viewCommandAtPoint(current, finished.menu.position) : null;
        if (command) options.onCommand(command);
      } else if (finished.model) {
        options.onObject(finished.faceIndices, current);
      }
    };
    const pointerCancel = event => { if (gesture && event.pointerId === gesture.id) cancel(); };
    const key = event => { if (gesture && event.key === "Escape") { event.preventDefault(); event.stopPropagation(); cancel(); } };
    const context = event => { event.preventDefault(); };
    canvas.addEventListener("pointerdown", down, true);
    canvas.addEventListener("contextmenu", context);
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", pointerCancel);
    canvas.addEventListener("lostpointercapture", pointerCancel);
    window.addEventListener("blur", cancel);
    window.addEventListener("keydown", key, true);
    return {
      cancel,
      dispose() {
        if (disposed) return;
        disposed = true;
        canvas.removeEventListener("pointerdown", down, true);
        canvas.removeEventListener("contextmenu", context);
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", up);
        window.removeEventListener("pointercancel", pointerCancel);
        canvas.removeEventListener("lostpointercapture", pointerCancel);
        window.removeEventListener("blur", cancel);
        window.removeEventListener("keydown", key, true);
        cancel();
      }
    };
  }

  /* Estimate visible projected coverage fraction of each range highlight from Hermes default iso view. */
  function computeLargeRangeSet(model) {
    const large = new Set();
    const pos = model?.positions;
    if (!pos || pos.length < 9 || !list(model.highlights).length) return large;
    const triCount = pos.length / 9;
    let minU = Infinity, maxU = -Infinity, minV = Infinity, maxV = -Infinity;
    const uv = new Float32Array(triCount * 6);
    for (let t = 0; t < triCount; t++) {
      for (let k = 0; k < 3; k++) {
        const x = pos[t * 9 + k * 3], y = pos[t * 9 + k * 3 + 1], z = pos[t * 9 + k * 3 + 2];
        const u = x * HERMES_ISO_U[0] + y * HERMES_ISO_U[1] + z * HERMES_ISO_U[2];
        const v = x * HERMES_ISO_V[0] + y * HERMES_ISO_V[1] + z * HERMES_ISO_V[2];
        uv[t * 6 + k * 2] = u; uv[t * 6 + k * 2 + 1] = v;
        if (u < minU) minU = u; if (u > maxU) maxU = u;
        if (v < minV) minV = v; if (v > maxV) maxV = v;
      }
    }
    const span = Math.max(maxU - minU, maxV - minV, 1e-6);
    const W = 160, pad = 10, scale = (W - 2 * pad) / span, cu = (minU + maxU) / 2, cv = (minV + maxV) / 2;
    const c = document.createElement("canvas"); c.width = W; c.height = W;
    const ctx = c.getContext("2d", { willReadFrequently: true });
    if (!ctx) return large;
    const countPixels = indices => {
      ctx.clearRect(0, 0, W, W);
      ctx.fillStyle = "#fff";
      for (let idx = 0; idx < indices.length; idx++) {
        const t = indices[idx], o = t * 6;
        ctx.beginPath();
        ctx.moveTo(W / 2 + (uv[o] - cu) * scale, W / 2 - (uv[o + 1] - cv) * scale);
        ctx.lineTo(W / 2 + (uv[o + 2] - cu) * scale, W / 2 - (uv[o + 3] - cv) * scale);
        ctx.lineTo(W / 2 + (uv[o + 4] - cu) * scale, W / 2 - (uv[o + 5] - cv) * scale);
        ctx.closePath();
        ctx.fill();
      }
      const data = ctx.getImageData(0, 0, W, W).data;
      let count = 0;
      for (let i = 3; i < data.length; i += 4) if (data[i] > 0) count++;
      return count;
    };
    const allIdx = new Int32Array(triCount);
    for (let i = 0; i < triCount; i++) allIdx[i] = i;
    const wholePx = countPixels(allIdx);
    if (!wholePx) return large;
    for (const h of model.highlights) {
      if (h.kind !== "range") continue;
      if (countPixels(h.triangles) / wholePx > 0.5) large.add(h.issue_number);
    }
    return large;
  }

  /* Spec Rev-4 §1.8: separate outer boundary edges (count === 1) from interior shared edges (count === 2)
     for dynamic view-dependent silhouette computation — NEVER draw internal face/mesh edges. */
  function buildContourEdgeData(positions, triangles) {
    const keyPt = (x, y, z) => `${Math.round(x * 1e4)},${Math.round(y * 1e4)},${Math.round(z * 1e4)}`;
    const edgeMap = new Map();
    for (const t of triangles) {
      const o = t * 9;
      const p0 = [positions[o], positions[o + 1], positions[o + 2]];
      const p1 = [positions[o + 3], positions[o + 4], positions[o + 5]];
      const p2 = [positions[o + 6], positions[o + 7], positions[o + 8]];
      const ux = p1[0] - p0[0], uy = p1[1] - p0[1], uz = p1[2] - p0[2];
      const vx = p2[0] - p0[0], vy = p2[1] - p0[1], vz = p2[2] - p0[2];
      let nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
      const nl = Math.hypot(nx, ny, nz) || 1;
      nx /= nl; ny /= nl; nz /= nl;
      const pts = [p0, p1, p2], ks = pts.map(p => keyPt(p[0], p[1], p[2]));
      for (const [a, b] of [[0, 1], [1, 2], [2, 0]]) {
        const k = ks[a] < ks[b] ? `${ks[a]}|${ks[b]}` : `${ks[b]}|${ks[a]}`;
        let entry = edgeMap.get(k);
        if (!entry) { entry = { a: pts[a], b: pts[b], normals: [] }; edgeMap.set(k, entry); }
        entry.normals.push([nx, ny, nz]);
      }
    }
    const boundary = [], interior = [];
    for (const entry of edgeMap.values()) {
      if (entry.normals.length === 1) {
        boundary.push(entry.a[0], entry.a[1], entry.a[2], entry.b[0], entry.b[1], entry.b[2]);
      } else if (entry.normals.length === 2) {
        const [n0, n1] = entry.normals;
        // Skip coplanar internal triangle edges (they can never become silhouette edges).
        if (n0[0] * n1[0] + n0[1] * n1[1] + n0[2] * n1[2] < 0.9995) {
          interior.push(
            entry.a[0], entry.a[1], entry.a[2],
            entry.b[0], entry.b[1], entry.b[2],
            n0[0], n0[1], n0[2], n1[0], n1[1], n1[2]
          );
        }
      }
    }
    return { boundary: new Float32Array(boundary), interior: new Float32Array(interior) };
  }

  function evaluateContourGeometry(edgeData, viewDir) {
    const out = [];
    const b = edgeData.boundary;
    for (let i = 0; i < b.length; i++) out.push(b[i]);
    const intr = edgeData.interior;
    const dx = viewDir.x, dy = viewDir.y, dz = viewDir.z;
    for (let i = 0; i < intr.length; i += 12) {
      const d0 = intr[i + 6] * dx + intr[i + 7] * dy + intr[i + 8] * dz;
      const d1 = intr[i + 9] * dx + intr[i + 10] * dy + intr[i + 11] * dz;
      if ((d0 >= 0) !== (d1 >= 0)) {
        out.push(intr[i], intr[i + 1], intr[i + 2], intr[i + 3], intr[i + 4], intr[i + 5]);
      }
    }
    return new Float32Array(out);
  }

  /* Crease-angle smooth vertex normals (24° threshold, matching CAD feature edges):
     flat planar faces keep crisp exact normals while cylinders, fillets & sloped wings shade smoothly. */
  function computeSmoothNormalsWithCrease(positions, creaseDeg = 24) {
    const triCount = positions.length / 9;
    const normals = new Float32Array(positions.length);
    const fnx = new Float32Array(triCount);
    const fny = new Float32Array(triCount);
    const fnz = new Float32Array(triCount);
    const farea = new Float32Array(triCount);
    const vertMap = new Map();
    const cosCrease = Math.cos(creaseDeg * Math.PI / 180);
    const keyPt = (x, y, z) => `${Math.round(x * 1e4)},${Math.round(y * 1e4)},${Math.round(z * 1e4)}`;

    for (let t = 0; t < triCount; t++) {
      const o = t * 9;
      const x0 = positions[o], y0 = positions[o + 1], z0 = positions[o + 2];
      const x1 = positions[o + 3], y1 = positions[o + 4], z1 = positions[o + 5];
      const x2 = positions[o + 6], y2 = positions[o + 7], z2 = positions[o + 8];
      const ux = x1 - x0, uy = y1 - y0, uz = z1 - z0;
      const vx = x2 - x0, vy = y2 - y0, vz = z2 - z0;
      const cx = uy * vz - uz * vy, cy = uz * vx - ux * vz, cz = ux * vy - uy * vx;
      const len = Math.hypot(cx, cy, cz);
      if (len > 1e-12) {
        fnx[t] = cx / len; fny[t] = cy / len; fnz[t] = cz / len; farea[t] = len * 0.5;
      } else {
        fnz[t] = 1; farea[t] = 0;
      }
      for (let k = 0; k < 3; k++) {
        const ko = o + k * 3;
        const key = keyPt(positions[ko], positions[ko + 1], positions[ko + 2]);
        let bucket = vertMap.get(key);
        if (!bucket) { bucket = []; vertMap.set(key, bucket); }
        bucket.push(t);
      }
    }
    for (let t = 0; t < triCount; t++) {
      const o = t * 9;
      const nx = fnx[t], ny = fny[t], nz = fnz[t];
      for (let k = 0; k < 3; k++) {
        const ko = o + k * 3;
        const bucket = vertMap.get(keyPt(positions[ko], positions[ko + 1], positions[ko + 2]));
        let sx = 0, sy = 0, sz = 0;
        if (bucket && bucket.length > 1) {
          for (let i = 0; i < bucket.length; i++) {
            const nb = bucket[i];
            if (nx * fnx[nb] + ny * fny[nb] + nz * fnz[nb] >= cosCrease) {
              const w = farea[nb] || 1e-9;
              sx += fnx[nb] * w; sy += fny[nb] * w; sz += fnz[nb] * w;
            }
          }
        }
        const sl = Math.hypot(sx, sy, sz);
        if (sl > 1e-12) {
          normals[ko] = sx / sl; normals[ko + 1] = sy / sl; normals[ko + 2] = sz / sl;
        } else {
          normals[ko] = nx; normals[ko + 1] = ny; normals[ko + 2] = nz;
        }
      }
    }
    return normals;
  }

  /* Custom smooth CAD ShaderMaterial anchored at the 3 planar reference tones (#96A2B1 / #B9C4D0 / #DCE4EC)
     with continuous transition on curved surfaces (zero stepped bands, zero pure-white blow-out),
     vertex-shader invariance with MeshBasicMaterial, and dark-theme x-ray preserving >=80% luminance. */
  function createPartShaderMaterial() {
    return new THREE.ShaderMaterial({
      uniforms: {
        uDark: { value: 0.0 },
        uXray: { value: 0.0 },
        uOpacity: { value: 1.0 },
        uLightDir: { value: new THREE.Vector3(0.28, -0.48, 0.83).normalize() },
        uLowColor: { value: new THREE.Color(0x96a2b1) },
        uMidColor: { value: new THREE.Color(0xb9c4d0) },
        uTopColor: { value: new THREE.Color(0xdce4ec) },
        uRimColor: { value: new THREE.Color(0x68e78e) }
      },
      vertexShader: [
        "varying vec3 vWorldNormal;",
        "varying vec3 vViewDir;",
        "void main() {",
        "  vec4 mvPosition = modelViewMatrix * vec4(position, 1.0);",
        "  vec4 worldPos = modelMatrix * vec4(position, 1.0);",
        "  vWorldNormal = normalize(mat3(modelMatrix) * normal);",
        "  vViewDir = normalize(cameraPosition - worldPos.xyz);",
        "  gl_Position = projectionMatrix * mvPosition;",
        "}"
      ].join("\n"),
      fragmentShader: [
        "uniform float uDark;",
        "uniform float uXray;",
        "uniform float uOpacity;",
        "uniform vec3 uLightDir;",
        "uniform vec3 uLowColor;",
        "uniform vec3 uMidColor;",
        "uniform vec3 uTopColor;",
        "uniform vec3 uRimColor;",
        "varying vec3 vWorldNormal;",
        "varying vec3 vViewDir;",
        "void main() {",
        "  vec3 n = normalize(vWorldNormal);",
        "  vec3 v = normalize(vViewDir);",
        "  float ndotl = abs(dot(n, uLightDir));",
        "  float viewCue = abs(dot(n, v));",
        "  float s = clamp(ndotl, 0.0, 1.0);",
        "  vec3 col;",
        "  if (s < 0.50) {",
        "    float k = clamp((s - 0.22) / (0.50 - 0.22), 0.0, 1.0);",
        "    col = mix(uLowColor, uMidColor, k);",
        "  } else {",
        "    float k = clamp((s - 0.50) / (0.84 - 0.50), 0.0, 1.0);",
        "    col = mix(uMidColor, uTopColor, k);",
        "  }",
        "  if (uDark > 0.5) {",
        "    if (uXray > 0.5) {",
        "      col = mix(col, vec3(0.89, 0.92, 0.95), 0.28);",
        "    }",
        "    float fresnel = pow(1.0 - clamp(viewCue, 0.0, 1.0), 2.6);",
        "    col = mix(col, uRimColor, fresnel * 0.22);",
        "  }",
        "  gl_FragColor = vec4(col, uOpacity);",
        "}"
      ].join("\n"),
      side: THREE.FrontSide,
      transparent: false,
      depthTest: true,
      depthFunc: THREE.LessEqualDepth,
      depthWrite: false,
      polygonOffset: true,
      polygonOffsetFactor: 1,
      polygonOffsetUnits: 3
    });
  }

  /* Build AABB block index over triangles for fast Hermes selectionCameraPose raycast scoring. */
  function buildFocusBlocks(positions) {
    const triCount = positions.length / 9;
    const blockSize = 64;
    const blocks = [];
    for (let start = 0; start < triCount; start += blockSize) {
      const end = Math.min(triCount, start + blockSize);
      const box = new THREE.Box3();
      const v = new THREE.Vector3();
      for (let t = start; t < end; t++) {
        const o = t * 9;
        v.set(positions[o], positions[o + 1], positions[o + 2]); box.expandByPoint(v);
        v.set(positions[o + 3], positions[o + 4], positions[o + 5]); box.expandByPoint(v);
        v.set(positions[o + 6], positions[o + 7], positions[o + 8]); box.expandByPoint(v);
      }
      blocks.push({ start, end, box });
    }
    return blocks;
  }

  function install(options) {
    installation?.destroy();
    const D = options.document, host = options.host, getPlan = options.getPagePlan;
    const models = list(D.viewer?.models), issues = new Map(list(D.issues).map(i => [i.number, i]));
    const cats = new Map(list(D.categories).map(c => [c.number, c]));
    const reduced = matchMedia("(prefers-reduced-motion: reduce)");
    const abort = new AbortController(), events = { signal: abort.signal };
    let domAbort = new AbortController();
    const domEvents = () => ({ signal: domAbort.signal });
    const savedCameras = new WeakMap(), seenHosts = new WeakSet(), xrayPrefs = new WeakMap(), snapshots = new Set();
    const modelForImage = index => models.findIndex(m => m.views.some(v => v.evidence_index === index));
    const issueModel = n => models.findIndex(m => m.highlights.some(h => h.issue_number === n));

    let renderer, scene, camera, controls, menuController;
    let depthPrepassMesh = null, baseMesh = null, edgeLinesFront = null, edgeLinesBack = null;
    let overlaysFront = [], overlaysBack = [];
    let largeUnionFront = null, largeUnionBack = null, largeUnionOutlineFront = null, largeUnionOutlineBack = null, fieldMesh = null;
    let activeLargeScopeKey = null;
    const largeUnionCache = new Map();
    let modelPositions = null, modelBounds = null, modelRadius = 1, focusBlocks = [];
    let canvasHost = null, modelIndex = -1, largeRangeSet = new Set();
    let isDarkTheme = document.documentElement.dataset.theme === "dark";
    let xrayEnabled = false, occludedSelection = false;
    const hiddenKinds = new Set(); // "exact" | "range" (Spec Rev-4 §5.5 clickable legend toggles)
    let renderFrame = 0, hoverFrame = 0, staticFrame = 0, leaveTimer = 0, idleTimer = 0;
    let cameraMotion = null, coverRotation = false, lastAutoRotateTime = 0, printing = false, unavailable = false;
    let lastContourDir = null;
    let modal = null, modalModel = null, modalList = null, modalInfo = null, modalCatSeg = null;
    let overlap = null, radialMenuEl = null, compassCubeEl = null, opener = null, originalOverflow = "";
    let scalarButton = null, scalarLegend = null, scalarMenu = null, viewMenu = null, viewBtn = null;
    let xrayWrap = null, xrayButton = null, xrayHint = null, dtip = null;
    let ovHover = null, ovPin = null, catHover = null, modalSelected = null;
    let filterCategory = null, scalarIndex = -1, destroyed = false, observer = null;
    let cells = [], categoryLabels = [], statusHeadings = [], catStrips = new Map(), kpis = [];
    let tipCard = null, ovViewSeg = null, overviewModel = null, overviewWrap = null, overviewStage = null;
    let ovCapEl = null, ovCapDefaultHtml = "", groupMode = false;
    const originalTransforms = new WeakMap(), originalKpis = new WeakMap();
    let groupAnimations = [];

    const activeSelection = () => modal ? modalSelected : (ovHover || ovPin || catHover || null);
    const makeBtn = (text, action, cls = "", signal = abort.signal) => {
      const b = node("button", "rv-button " + cls, text); b.type = "button";
      b.addEventListener("click", action, { signal }); return b;
    };
    const emit = () => {
      const sel = activeSelection();
      document.dispatchEvent(new CustomEvent("report-selection-change", {
        detail: { issueNumber: sel?.issueNumber ?? sel?.numbers?.[0] ?? null, categoryNumber: sel?.categoryNumber ?? null }
      }));
    };
    const planPage = (kind, key) => {
      const p = getPlan?.() || {};
      if (kind === "issue" || kind === "category") {
        const value = (kind === "issue" ? p.issue_pages : p.category_pages)?.[String(key)];
        return Number.isInteger(value) && value > 0 ? value - 1 : undefined;
      }
      return list(p.pages).findIndex(x => x.kind === "gaps" && list(x.rows).some(r => r.number === key || list(r.gap_group_numbers).includes(key)));
    };
    const visibleNumbers = () => filterCategory ? list(cats.get(filterCategory)?.issue_numbers) : [...issues.keys()];
    const scopeNumbers = () => {
      const sel = activeSelection();
      return sel ? list(sel.numbers) : visibleNumbers();
    };

    /* Spec Rev-4 §5.5 (Item #6): disambiguate every issue row across part_name, check_name, and measured quantity. */
    function disambiguatedDescriptor(n, poolNumbers) {
      const i = issues.get(n);
      if (!i) return { primary: `#${n}`, sub: "", measure: "", title: `#${n}` };
      const pool = poolNumbers.map(x => issues.get(x)).filter(Boolean);
      const samePart = pool.filter(x => x.part_name === i.part_name).length > 1;
      const samePartCheck = samePart && pool.filter(x => x.part_name === i.part_name && x.check_name === i.check_name).length > 1;
      const located = issueModel(n) >= 0;
      const firstMeasure = list(i.measured).find(m => m && m.label)?.label || "";
      const primary = i.part_name + (located ? "" : " · 未标出");
      const sub = samePart ? (i.check_name || "") : "";
      const measure = samePartCheck ? firstMeasure : "";
      const titleParts = [i.part_name, i.check_name, samePartCheck ? firstMeasure : ""].filter(Boolean);
      return { primary, sub, measure, title: titleParts.join(" · ") };
    }
    function appendIssueText(container, desc) {
      const wrap = node("span", "rv-list-text");
      wrap.append(node("span", "rv-list-primary trunc", desc.primary));
      if (desc.sub) wrap.append(node("span", "rv-list-sub trunc", desc.sub));
      if (desc.measure) wrap.append(node("span", "rv-list-measure trunc", desc.measure));
      container.append(wrap);
    }

    const scrollToIssueCard = n => {
      if (window.reportRuntime?.jumpToIssue?.(n)) return;
      const pageIdx = planPage("issue", n);
      const card = host.querySelector(`.issue-card[data-issue="${n}"]`);
      const mapRow = host.querySelector(`.issue-map-row[data-issue="${n}"]`);
      if (mapRow && window.DFMIssueMap?.revealIssue?.(n)) return;
      const targetEl = card || mapRow || (Number.isInteger(pageIdx) && pageIdx >= 0 ? document.getElementById("report-page-" + (pageIdx + 1)) : null);
      if (!targetEl) return;
      if (card && window.DFMIssueMap?.flashAfterScroll) {
        window.DFMIssueMap.flashAfterScroll(card, card, "rv-card-flash", 1050, "center");
        return;
      }
      targetEl.scrollIntoView({ block: card ? "center" : "start", behavior: reduced.matches ? "instant" : "smooth" });
      if (card && !reduced.matches) {
        card.classList.remove("rv-card-flash"); void card.offsetWidth; card.classList.add("rv-card-flash");
        setTimeout(() => card.classList.remove("rv-card-flash"), 1050);
      }
    };

    /* ---------- Clickable Legend Toggles (Spec Rev-4 §5.5) ---------- */
    function syncLegendUI() {
      document.querySelectorAll("[data-rv-kind-toggle]").forEach(el => {
        const k = el.dataset.rvKindToggle;
        const hidden = hiddenKinds.has(k);
        el.classList.toggle("rv-kind-hidden", hidden);
        el.setAttribute("aria-pressed", String(!hidden));
      });
    }
    function toggleHighlightKind(kind) {
      if (hiddenKinds.has(kind)) hiddenKinds.delete(kind);
      else hiddenKinds.add(kind);
      syncLegendUI();
      updateHighlights();
    }
    function wireLegendContainer(container, signal) {
      if (!container) return;
      for (const span of [...container.children]) {
        const sw = span.querySelector(".sw.x, .sw.p, i.x, i.p");
        if (!sw) continue;
        const kind = (sw.classList.contains("x")) ? "exact" : "range";
        span.classList.add("rv-legend-btn");
        span.dataset.rvKindToggle = kind;
        span.setAttribute("role", "button");
        span.tabIndex = 0;
        span.title = kind === "exact" ? "点击隐藏或显示准确位置高亮" : "点击隐藏或显示所在范围高亮";
        if (span._rvLegendWired) continue;
        span._rvLegendWired = true;
        span.addEventListener("pointerdown", e => e.stopPropagation(), { signal });
        span.addEventListener("pointerup", e => e.stopPropagation(), { signal });
        span.addEventListener("dblclick", e => e.stopPropagation(), { signal });
        span.addEventListener("click", e => { e.stopPropagation(); toggleHighlightKind(kind); }, { signal });
        span.addEventListener("keydown", e => {
          if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.stopPropagation(); toggleHighlightKind(kind); }
        }, { signal });
      }
      syncLegendUI();
    }

    /* ---------- 3D Geometry, Shaded+Edges, Two-Pass X-Ray & Dynamic Silhouette Contours ---------- */
    function paletteColors() {
      return isDarkTheme
        ? { exact: 0xff5c63, range: 0xf2c14e, contour: 0xf2c14e, edge: 0x17232e, edgeXray: 0x17232e }
        : { exact: 0xd1242f, range: 0xe0ad2e, contour: 0xb98a14, edge: 0x17232e, edgeXray: 0x17232e };
    }

    function applyThemeLighting() {
      if (!scene) return;
      const pal = paletteColors();
      if (baseMesh) {
        baseMesh.material.uniforms.uDark.value = isDarkTheme ? 1.0 : 0.0;
        baseMesh.material.uniforms.uXray.value = xrayEnabled ? 1.0 : 0.0;
        // Spec Rev-5 §1.11: light-theme x-ray ~20% translucent; dark-theme x-ray keeps >=80% lit-surface luminance
        // while overlaysBack & edgeLinesBack render after baseMesh so occluded highlights & internal edges shine through.
        baseMesh.material.uniforms.uOpacity.value = xrayEnabled ? (isDarkTheme ? 0.84 : 0.22) : 1.0;
      }
      if (edgeLinesFront) {
        // Spec Rev-5 §5.2: crisp dark gray #17232E (~50%+) above highlights in both light and dark themes.
        edgeLinesFront.material.color.setHex(pal.edge);
        edgeLinesFront.material.opacity = 0.56;
      }
      if (edgeLinesBack) {
        edgeLinesBack.material.color.setHex(pal.edge);
        edgeLinesBack.material.opacity = isDarkTheme ? 0.24 : 0.18;
      }
      [...overlaysFront, ...overlaysBack].forEach(m => m.material.color.setHex(m.userData.kind === "exact" ? pal.exact : pal.range));
      for (const entry of largeUnionCache.values()) {
        if (entry.unionFront) entry.unionFront.material.color.setHex(pal.range);
        if (entry.unionBack) entry.unionBack.material.color.setHex(pal.range);
        if (entry.outlineFront) entry.outlineFront.material.color.setHex(pal.contour);
        if (entry.outlineBack) entry.outlineBack.material.color.setHex(pal.contour);
      }
      requestRender();
    }

    function syncXrayHintUI() {
      if (xrayHint) xrayHint.hidden = !(occludedSelection && !xrayEnabled);
    }

    function applyXrayMode() {
      if (!baseMesh) return;
      if (xrayEnabled) {
        baseMesh.material.transparent = true;
        baseMesh.material.depthWrite = false;
        baseMesh.material.depthTest = true;
        baseMesh.material.depthFunc = THREE.LessEqualDepth;
        baseMesh.material.uniforms.uXray.value = 1.0;
        baseMesh.material.uniforms.uOpacity.value = isDarkTheme ? 0.84 : 0.22;
        baseMesh.material.needsUpdate = true;
        if (edgeLinesBack) edgeLinesBack.visible = true;
      } else {
        baseMesh.material.transparent = false;
        // Keep depthWrite=false always: depthPrepassMesh owns the depth buffer with positive polygonOffset
        // so flat perpendicular faces (m=0, e.g. Top View) never fail LessEqualDepth on highlights.
        baseMesh.material.depthWrite = false;
        baseMesh.material.depthTest = true;
        baseMesh.material.depthFunc = THREE.LessEqualDepth;
        baseMesh.material.uniforms.uXray.value = 0.0;
        baseMesh.material.uniforms.uOpacity.value = 1.0;
        baseMesh.material.needsUpdate = true;
        if (edgeLinesBack) edgeLinesBack.visible = false;
      }
      if (xrayButton) xrayButton.setAttribute("aria-checked", xrayEnabled ? "true" : "false");
      syncXrayHintUI();
      applyThemeLighting();
      updateHighlights();
    }

    function syncDynamicContours(force = false) {
      if (!camera || !largeUnionOutlineFront?.userData?.edgeData) return;
      const dir = orthographicCameraOrientation(camera).direction;
      if (!force && lastContourDir && lastContourDir.dot(dir) > 0.9998) return;
      lastContourDir = dir.clone();
      const coords = evaluateContourGeometry(largeUnionOutlineFront.userData.edgeData, dir);
      largeUnionOutlineFront.geometry.setAttribute("position", new THREE.BufferAttribute(coords, 3));
      largeUnionOutlineFront.geometry.computeBoundingSphere();
      if (largeUnionOutlineBack) {
        largeUnionOutlineBack.geometry = largeUnionOutlineFront.geometry;
      }
    }

    function syncCompass() {
      if (compassCubeEl && camera) {
        compassCubeEl.style.transform = compassCubeTransform(camera.quaternion);
      }
    }

    function disposeSceneObjects() {
      const seenGeos = new Set();
      const cachedObjs = [];
      for (const entry of largeUnionCache.values()) {
        if (entry.unionFront) cachedObjs.push(entry.unionFront);
        if (entry.unionBack) cachedObjs.push(entry.unionBack);
        if (entry.outlineFront) cachedObjs.push(entry.outlineFront);
        if (entry.outlineBack) cachedObjs.push(entry.outlineBack);
      }
      largeUnionCache.clear();
      const all = [
        depthPrepassMesh, baseMesh, edgeLinesFront, edgeLinesBack,
        ...overlaysFront, ...overlaysBack, ...cachedObjs, fieldMesh
      ].filter(Boolean);
      for (const obj of all) {
        scene?.remove(obj);
        if (obj.geometry && !seenGeos.has(obj.geometry)) { seenGeos.add(obj.geometry); obj.geometry.dispose(); }
        obj.material?.dispose?.();
      }
      depthPrepassMesh = null; baseMesh = null; edgeLinesFront = null; edgeLinesBack = null;
      overlaysFront = []; overlaysBack = [];
      largeUnionFront = null; largeUnionBack = null; largeUnionOutlineFront = null; largeUnionOutlineBack = null; fieldMesh = null;
      activeLargeScopeKey = null;
      lastContourDir = null;
    }

    /* Spec Rev-10 §1.8: reuse static view's exact per-view large_range set (zero new document fields,
       zero geometry recomputation) and draw ONE unified outer/silhouette contour for the faint union. */
    function scopeLargeRangeSet(m, scopeCatNum) {
      if (scopeCatNum !== null && scopeCatNum !== undefined) {
        const catEvIdx = cats.get(scopeCatNum)?.overview_image_index;
        const catEv = Number.isInteger(catEvIdx) ? D.evidence?.[catEvIdx] : null;
        if (list(catEv?.regions).length) {
          return new Set(catEv.regions.filter(r => r.large_range).map(r => r.issue_number));
        }
      } else {
        const ovIdx = D.report?.overview_image_index ?? D.overview_image_index;
        const ovEv = Number.isInteger(ovIdx) ? D.evidence?.[ovIdx] : null;
        if (list(ovEv?.regions).length) {
          return new Set(ovEv.regions.filter(r => r.large_range).map(r => r.issue_number));
        }
      }
      // Fallback for synthetic fixtures where overview_image_index isn't set: read m.views regions.
      const precomputedLarge = new Set();
      let hasEvidenceRegions = false;
      for (const v of list(m.views)) {
        const ev = D.evidence?.[v.evidence_index];
        if (list(ev?.regions).length) {
          hasEvidenceRegions = true;
          for (const reg of ev.regions) {
            if (reg.large_range) precomputedLarge.add(reg.issue_number);
          }
        }
      }
      return hasEvidenceRegions ? precomputedLarge : computeLargeRangeSet(m);
    }

    function syncScopeLargeUnion() {
      if (modelIndex < 0 || !modelPositions || !scene) return;
      const m = models[modelIndex];
      const scopeCat = modal ? filterCategory : null;
      const scopeKey = scopeCat === null ? "all" : "cat:" + scopeCat;
      if (scopeKey === activeLargeScopeKey && largeUnionCache.has(scopeKey)) return;

      // Hide previously active union meshes.
      for (const obj of [largeUnionFront, largeUnionBack, largeUnionOutlineFront, largeUnionOutlineBack]) {
        if (obj) obj.visible = false;
      }

      let entry = largeUnionCache.get(scopeKey);
      if (!entry) {
        const set = scopeLargeRangeSet(m, scopeCat);
        const scopeAllowed = scopeCat === null ? null : new Set(list(cats.get(scopeCat)?.issue_numbers));
        const unionTris = new Set();
        for (const h of m.highlights) {
          if (h.kind !== "range" || !set.has(h.issue_number)) continue;
          if (scopeAllowed && !scopeAllowed.has(h.issue_number)) continue;
          for (const t of h.triangles) unionTris.add(t);
        }
        let unionFront = null, unionBack = null, outlineFront = null, outlineBack = null;
        if (unionTris.size) {
          const pal = paletteColors();
          const unionArr = [...unionTris];
          const upoints = new Float32Array(unionArr.length * 9);
          for (let idx = 0; idx < unionArr.length; idx++) {
            const src = unionArr[idx] * 9;
            for (let k = 0; k < 9; k++) upoints[idx * 9 + k] = modelPositions[src + k];
          }
          const ug = new THREE.BufferGeometry();
          ug.setAttribute("position", new THREE.BufferAttribute(upoints, 3));
          unionFront = new THREE.Mesh(ug, new THREE.MeshBasicMaterial({
            color: pal.range, transparent: true, opacity: 0.15,
            depthTest: true, depthFunc: THREE.LessEqualDepth, depthWrite: false,
            polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -4,
            side: THREE.FrontSide
          }));
          unionFront.renderOrder = 2;
          unionFront.visible = false;
          scene.add(unionFront);

          unionBack = new THREE.Mesh(ug, new THREE.MeshBasicMaterial({
            color: pal.range, transparent: true, opacity: 0.075,
            depthTest: true, depthFunc: THREE.GreaterDepth, depthWrite: false,
            polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -4,
            side: THREE.DoubleSide
          }));
          unionBack.renderOrder = 3;
          unionBack.visible = false;
          scene.add(unionBack);

          const edgeData = buildContourEdgeData(modelPositions, unionArr);
          if (edgeData.boundary.length || edgeData.interior.length) {
            const lg = new THREE.BufferGeometry();
            lg.setAttribute("position", new THREE.BufferAttribute(edgeData.boundary, 3));
            outlineFront = new THREE.LineSegments(lg, new THREE.LineBasicMaterial({
              color: pal.contour, transparent: true, opacity: 0.92,
              depthTest: true, depthFunc: THREE.LessEqualDepth, depthWrite: false
            }));
            outlineFront.userData = { edgeData };
            outlineFront.renderOrder = 7;
            outlineFront.visible = false;
            scene.add(outlineFront);

            outlineBack = new THREE.LineSegments(lg, new THREE.LineBasicMaterial({
              color: pal.contour, transparent: true, opacity: 0.44,
              depthTest: true, depthFunc: THREE.GreaterDepth, depthWrite: false
            }));
            outlineBack.renderOrder = 7;
            outlineBack.visible = false;
            scene.add(outlineBack);
          }
        }
        entry = { set, unionFront, unionBack, outlineFront, outlineBack };
        largeUnionCache.set(scopeKey, entry);
      }

      activeLargeScopeKey = scopeKey;
      largeRangeSet = entry.set;
      largeUnionFront = entry.unionFront;
      largeUnionBack = entry.unionBack;
      largeUnionOutlineFront = entry.outlineFront;
      largeUnionOutlineBack = entry.outlineBack;
      for (let i = 0; i < overlaysFront.length; i++) {
        const isLarge = overlaysFront[i].userData.kind === "range" && largeRangeSet.has(overlaysFront[i].userData.issueNumber);
        overlaysFront[i].userData.largeRange = isLarge;
        if (overlaysBack[i]) overlaysBack[i].userData.largeRange = isLarge;
      }
      lastContourDir = null;
      syncDynamicContours(true);
    }

    function geometry(index) {
      if (index === modelIndex) return;
      modelIndex = index; const m = models[index];
      if (!m) return;
      disposeSceneObjects();
      largeRangeSet = scopeLargeRangeSet(m, modal ? filterCategory : null);

      // Verify outward CCW winding (signed volume >= 0); flip if a third-party mesh is inverted.
      const pos = new Float32Array(m.positions);
      let signedVol = 0;
      for (let i = 0; i < pos.length; i += 9) {
        const x0 = pos[i], y0 = pos[i + 1], z0 = pos[i + 2];
        const x1 = pos[i + 3], y1 = pos[i + 4], z1 = pos[i + 5];
        const x2 = pos[i + 6], y2 = pos[i + 7], z2 = pos[i + 8];
        signedVol += x0 * (y1 * z2 - z1 * y2) + y0 * (z1 * x2 - x1 * z2) + z0 * (x1 * y2 - y1 * x2);
      }
      if (signedVol < -1e-6) {
        for (let i = 0; i < pos.length; i += 9) {
          for (let k = 0; k < 3; k++) { const tmp = pos[i + 3 + k]; pos[i + 3 + k] = pos[i + 6 + k]; pos[i + 6 + k] = tmp; }
        }
      }
      modelPositions = pos;
      modelBounds = new THREE.Box3(new THREE.Vector3(...m.bounds.minimum), new THREE.Vector3(...m.bounds.maximum));
      modelRadius = Math.max(modelBounds.getSize(new THREE.Vector3()).length() / 2, 1e-4);
      focusBlocks = buildFocusBlocks(pos);

      const pal = paletteColors();
      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
      // Spec Rev-5 §5.2: crease-angle smooth normals (24°) keep flat planes crisp and fillets/cylinders smooth.
      geo.setAttribute("normal", new THREE.BufferAttribute(computeSmoothNormalsWithCrease(pos, 24), 3));

      // Pass 0: depth-only prepass establishes the exact frontmost part surface in the depth buffer.
      // Positive polygonOffset (+2, +6) pushes z_buf strictly behind highlights (-1, -4) and GL_LINES (0, 0)
      // even on dead-on perpendicular flat planes (m=0, e.g. Top View).
      depthPrepassMesh = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
        colorWrite: false, depthWrite: true, depthTest: true, side: THREE.FrontSide,
        polygonOffset: true, polygonOffsetFactor: 2, polygonOffsetUnits: 6
      }));
      depthPrepassMesh.renderOrder = 0;
      scene.add(depthPrepassMesh);

      // Pass 1: smooth CAD shaded part (frontmost shell only; zero self-occlusion blotches in x-ray).
      baseMesh = new THREE.Mesh(geo, createPartShaderMaterial());
      baseMesh.renderOrder = 1;
      scene.add(baseMesh);

      // Pass 5/6: Hermes-matched 24° feature edges (#17232E @ ~56% front; subtle hidden edges in x-ray).
      // Drawn ABOVE highlights and scalar clouds (renderOrder 6 > 2/3/4, Spec Rev-5 §5.2).
      const edgeGeo = new THREE.EdgesGeometry(geo, 24);
      edgeLinesFront = new THREE.LineSegments(edgeGeo, new THREE.LineBasicMaterial({
        color: pal.edge, transparent: true, opacity: 0.56,
        depthTest: true, depthFunc: THREE.LessEqualDepth, depthWrite: false
      }));
      edgeLinesFront.renderOrder = 6;
      scene.add(edgeLinesFront);

      edgeLinesBack = new THREE.LineSegments(edgeGeo, new THREE.LineBasicMaterial({
        color: pal.edge, transparent: true, opacity: 0.18,
        depthTest: true, depthFunc: THREE.GreaterDepth, depthWrite: false
      }));
      edgeLinesBack.renderOrder = 5;
      edgeLinesBack.visible = false;
      scene.add(edgeLinesBack);

      for (const h of m.highlights) {
        const isLarge = h.kind === "range" && largeRangeSet.has(h.issue_number);
        const points = new Float32Array(h.triangles.length * 9);
        for (let idx = 0; idx < h.triangles.length; idx++) {
          const src = h.triangles[idx] * 9;
          for (let k = 0; k < 9; k++) points[idx * 9 + k] = pos[src + k];
        }
        const g = new THREE.BufferGeometry();
        g.setAttribute("position", new THREE.BufferAttribute(points, 3));
        const IndexArray = h.triangles.length * 3 > 65535 ? Uint32Array : Uint16Array;
        g.setIndex(new THREE.BufferAttribute(new IndexArray(h.triangles.length * 3), 1).setUsage(THREE.DynamicDrawUsage));
        const colHex = h.kind === "exact" ? pal.exact : pal.range;
        // Visible (front-unoccluded) highlight: FrontSide only, occluded by front geometry,
        // guaranteed strictly in front of z_buf even on perpendicular flat faces (m=0).
        const matFront = new THREE.MeshBasicMaterial({
          color: colHex, transparent: true, opacity: isLarge ? 0.15 : 0.72,
          depthTest: true, depthFunc: THREE.LessEqualDepth, depthWrite: false,
          polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -4,
          side: THREE.FrontSide
        });
        const meshFront = new THREE.Mesh(g, matFront);
        meshFront.userData = { issueNumber: h.issue_number, kind: h.kind, largeRange: isLarge, triangles: h.triangles };
        meshFront.renderOrder = 2;
        scene.add(meshFront);
        overlaysFront.push(meshFront);

        // Occluded (behind-geometry) highlight: ONLY drawn when X-ray is ON, at half concentration.
        const matBack = new THREE.MeshBasicMaterial({
          color: colHex, transparent: true, opacity: isLarge ? 0.075 : 0.36,
          depthTest: true, depthFunc: THREE.GreaterDepth, depthWrite: false,
          polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -4,
          side: THREE.DoubleSide
        });
        const meshBack = new THREE.Mesh(g, matBack);
        meshBack.userData = { issueNumber: h.issue_number, kind: h.kind, largeRange: isLarge };
        meshBack.renderOrder = 3;
        meshBack.visible = false;
        scene.add(meshBack);
        overlaysBack.push(meshBack);
      }
      syncScopeLargeUnion();

      // Initialize orthographic base half-height proportional to model radius (Hermes convention: default zoom ~ 1.0).
      const r = canvasHost?.getBoundingClientRect();
      const aspect = Math.max(1, r?.width || 1) / Math.max(1, r?.height || 1);
      const baseHalf = Math.max(modelRadius * 1.15, 1e-3);
      camera.top = baseHalf; camera.bottom = -baseHalf;
      camera.left = -baseHalf * aspect; camera.right = baseHalf * aspect;
      camera.updateProjectionMatrix();

      applyThemeLighting();
      updateHighlights();
    }

    function requestRender() {
      if (destroyed || printing || !renderer || !canvasHost || renderFrame) return;
      renderFrame = requestAnimationFrame(draw);
    }

    function poseFromState(direction, up, target, visibleHeight) {
      const dir = direction.clone().normalize();
      const distance = Math.max(modelRadius * 4, 1);
      const tempCam = camera.clone();
      tempCam.up.copy(up).normalize();
      tempCam.position.copy(target).addScaledVector(dir, distance);
      tempCam.lookAt(target);
      tempCam.updateMatrixWorld();
      return {
        target: target.clone(),
        quaternion: tempCam.quaternion.clone(),
        distance,
        visibleHeight
      };
    }

    function currentPose() {
      const target = controls.target.clone();
      const distance = Math.max(camera.position.distanceTo(target), modelRadius * 4, 1e-4);
      const visibleHeight = (camera.top - camera.bottom) / Math.max(camera.zoom, 1e-9);
      return { target, quaternion: camera.quaternion.clone(), distance, visibleHeight };
    }

    function applyPose(pose) {
      const forward = new THREE.Vector3(0, 0, 1).applyQuaternion(pose.quaternion).normalize();
      const up = new THREE.Vector3(0, 1, 0).applyQuaternion(pose.quaternion).normalize();
      controls.target.copy(pose.target);
      camera.position.copy(pose.target).addScaledVector(forward, pose.distance);
      camera.up.copy(up);
      camera.quaternion.copy(pose.quaternion);
      camera.lookAt(pose.target);
      camera.up.set(0, 1, 0).applyQuaternion(camera.quaternion).normalize();
      setOrthographicVisibleHeight(camera, pose.visibleHeight);
      updateOrthographicClipping(camera, modelBounds);
      controls.update();
      resizeDfmCameraControls(controls, camera, renderer.domElement);
      syncDynamicContours();
      syncCompass();
    }

    function animateToPose(targetPose, animate = true, duration = 280) {
      if (!animate || reduced.matches || printing) {
        cameraMotion = null;
        applyPose(targetPose);
        requestRender();
        return;
      }
      const from = currentPose();
      cameraMotion = { from, to: targetPose, start: performance.now(), duration };
      requestRender();
    }

    function draw(time) {
      renderFrame = 0; if (destroyed || printing || !canvasHost) return;
      if (cameraMotion) {
        const motion = cameraMotion;
        const rawT = Math.min(1, Math.max(0, (time - motion.start) / motion.duration));
        // Smooth cubic ease matching Hermes dfm-model-canvas.tsx (smoothstep / cubic out).
        const ease = motion.duration > 400
          ? 1 - Math.pow(1 - rawT, 3)
          : rawT * rawT * (3 - 2 * rawT);
        const q = motion.from.quaternion.clone().slerp(motion.to.quaternion, ease);
        const target = motion.from.target.clone().lerp(motion.to.target, ease);
        const distance = motion.from.distance + (motion.to.distance - motion.from.distance) * ease;
        const visibleHeight = motion.from.visibleHeight + (motion.to.visibleHeight - motion.from.visibleHeight) * ease;
        applyPose({ target, quaternion: q, distance, visibleHeight });
        if (rawT >= 1) {
          applyPose(motion.to);
          cameraMotion = null;
        }
      } else if (coverRotation && !reduced.matches && !document.hidden) {
        const dt = lastAutoRotateTime ? Math.min(0.1, (time - lastAutoRotateTime) / 1000) : 0.016;
        lastAutoRotateTime = time;
        // Spec 3.1: gentle 9 deg/sec rotation around Z-up after 2.5s idle on cover.
        const angle = (Math.PI / 20) * dt;
        const rot = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 0, 1), angle);
        const eye = camera.position.clone().sub(controls.target).applyQuaternion(rot);
        camera.position.copy(controls.target).add(eye);
        camera.up.applyQuaternion(rot).normalize();
        camera.lookAt(controls.target);
        camera.up.set(0, 1, 0).applyQuaternion(camera.quaternion).normalize();
        updateOrthographicClipping(camera, modelBounds);
        syncDynamicContours();
        syncCompass();
      } else {
        lastAutoRotateTime = 0;
      }
      renderer.render(scene, camera);
      if (cameraMotion || (coverRotation && !reduced.matches && !document.hidden)) requestRender();
    }

    function pauseRotation(resume) {
      coverRotation = false; lastAutoRotateTime = 0; clearTimeout(idleTimer);
      if (resume && canvasHost?.id === "coverModel" && !reduced.matches && !printing) {
        idleTimer = setTimeout(() => { coverRotation = true; lastAutoRotateTime = performance.now(); requestRender(); }, 2500);
      }
    }

    function clearSelection() {
      overlap?.remove(); overlap = null;
      occludedSelection = false;
      syncXrayHintUI();
      if (modal) {
        modalSelected = null;
        modalList?.querySelectorAll("[data-issue-number]").forEach(b => b.classList.remove("rv-selected"));
        if (scalarButton) scalarButton.disabled = true;
        setField(-1);
        renderModalInfo(null);
        updateHighlights();
        emit();
      } else if (ovPin || ovHover) {
        ovPin = null; ovHover = null;
        renderOverview(true);
      }
    }

    function dismissRadialMenu() {
      radialMenuEl?.remove();
      radialMenuEl = null;
    }

    function renderRadialMenu(menuState) {
      if (!menuState || !canvasHost) { dismissRadialMenu(); return; }
      if (!radialMenuEl || radialMenuEl.parentElement !== canvasHost) {
        dismissRadialMenu();
        radialMenuEl = node("div", "dfm-view-menu dfm-view-menu-theme rv-screen");
        radialMenuEl.setAttribute("role", "group");
        radialMenuEl.setAttribute("aria-label", "视图方向菜单");
        radialMenuEl.addEventListener("contextmenu", e => e.preventDefault());
        for (const sector of VIEW_COMMAND_SECTORS) {
          const a = radialPoint(sector.start, 100), b = radialPoint(sector.end, 100);
          const lblPos = radialPoint((sector.start + sector.end) / 2, 33);
          const btn = node("button", "dfm-view-sector");
          btn.type = "button"; btn.dataset.viewCommand = sector.command;
          btn.setAttribute("aria-label", sector.label);
          btn.style.clipPath = `polygon(50% 50%, ${a.x}% ${a.y}%, ${b.x}% ${b.y}%)`;
          const lbl = node("span", "dfm-view-sector-label");
          lbl.style.left = `${lblPos.x}%`; lbl.style.top = `${lblPos.y}%`;
          if (sector.face) {
            lbl.append(buildViewCubeEl(sector.face, false).space);
          } else {
            const sym = node("span", "dfm-view-tool-symbol");
            sym.append(makeToolSvg(sector.command));
            lbl.append(sym);
          }
          lbl.append(node("span", "", sector.label));
          btn.append(lbl);
          btn.addEventListener("click", e => { if (e.button === 0) { dismissRadialMenu(); runViewCommand(sector.command); } });
          radialMenuEl.append(btn);
        }
        const cancelBtn = node("button", "dfm-view-menu-cancel");
        cancelBtn.type = "button"; cancelBtn.setAttribute("aria-label", "取消视图手势");
        cancelBtn.style.width = `${VIEW_CANCEL_RADIUS * 2}px`;
        cancelBtn.style.height = `${VIEW_CANCEL_RADIUS * 2}px`;
        cancelBtn.append(node("span", "rv-cancel-label", "松开取消"), node("span", "dfm-view-menu-hint", "Esc"));
        cancelBtn.addEventListener("click", e => { if (e.button === 0) dismissRadialMenu(); });
        radialMenuEl.append(cancelBtn);
        canvasHost.append(radialMenuEl);
      }
      radialMenuEl.style.left = `${menuState.position.x}px`;
      radialMenuEl.style.top = `${menuState.position.y}px`;
      radialMenuEl.style.width = `${menuState.radius * 2}px`;
      radialMenuEl.style.height = `${menuState.radius * 2}px`;
      radialMenuEl.style.setProperty("--dfm-menu-scale", String(menuState.radius / VIEW_MENU_RADIUS));
      radialMenuEl.querySelectorAll(".dfm-view-sector").forEach(btn => {
        btn.setAttribute("aria-pressed", String(btn.dataset.viewCommand === menuState.activeCommand));
      });
      const cancelLbl = radialMenuEl.querySelector(".rv-cancel-label");
      if (cancelLbl) cancelLbl.textContent = menuState.needsCentering ? "移入中心" : "松开取消";
    }

    function runViewCommand(command) {
      pauseRotation(false);
      if (command === "up") standard("top", true);
      else if (command === "down") standard("bottom", true);
      else if (command === "left") standard("left", true);
      else if (command === "right") standard("right", true);
      else if (command === "align") alignNearestView(true);
      else if (command === "fit") fitWholeModel(true);
      pauseRotation(true);
    }

    function raycastModelHits(event) {
      if (!baseMesh || !camera || !renderer) return [];
      const r = renderer.domElement.getBoundingClientRect();
      if (!r.width || !r.height) return [];
      const ray = new THREE.Raycaster();
      ray.setFromCamera(new THREE.Vector2((event.clientX - r.left) / r.width * 2 - 1, 1 - (event.clientY - r.top) / r.height * 2), camera);
      return ray.intersectObject(baseMesh, false);
    }

    function issuesAtFaceIndices(faceIndices) {
      if (modelIndex < 0 || !faceIndices.length) return [];
      const m = models[modelIndex], allowed = new Set(visibleNumbers());
      // When X-ray is OFF, only match highlights on the front-most hit face (tolerance 1e-4);
      // when X-ray is ON, allow picking occluded highlights along the ray too.
      const hitSet = new Set(faceIndices);
      return [...new Set(
        m.highlights
          .filter(h => allowed.has(h.issue_number) && !hiddenKinds.has(h.kind) && h.triangles.some(t => hitSet.has(t)))
          .map(h => h.issue_number)
      )];
    }

    function showIssueMenu(numbers, pt, { isContextMenu = false } = {}) {
      overlap?.remove(); overlap = null;
      if (!canvasHost) return;
      const hasSel = Boolean(modal ? modalSelected : ovPin);
      if (!numbers.length && !(isContextMenu && hasSel)) {
        if (!isContextMenu) return;
      }
      overlap = node("div", "rv-overlap rv-screen");
      overlap.setAttribute("role", "menu");
      overlap.setAttribute("aria-label", isContextMenu ? "此处问题菜单" : "重叠问题选择");
      overlap.addEventListener("pointerdown", e => e.stopPropagation());
      overlap.addEventListener("pointerup", e => e.stopPropagation());
      overlap.addEventListener("contextmenu", e => e.preventDefault());
      const pool = visibleNumbers();
      overlap.append(node("div", "rv-overlap-head", numbers.length ? `此处有 ${numbers.length} 个问题` : "此处没有未通过问题"));
      numbers.forEach(n => {
        const desc = disambiguatedDescriptor(n, pool);
        const row = node("button", "rv-overlap-item" + (modalSelected?.issueNumber === n ? " on" : ""));
        row.type = "button"; row.setAttribute("role", "menuitem"); row.title = desc.title;
        row.append(node("span", "rv-pn", number(n)));
        appendIssueText(row, desc);
        row.addEventListener("click", e => {
          e.stopPropagation();
          overlap?.remove(); overlap = null;
          if (modal) selectIssue(n, false);
          else open({ issueNumber: n, opener: canvasHost });
        });
        overlap.append(row);
      });
      if (isContextMenu && hasSel) {
        overlap.append(node("div", "rv-overlap-sep"));
        const clr = node("button", "rv-overlap-item rv-overlap-clear", "取消选中");
        clr.type = "button"; clr.setAttribute("role", "menuitem");
        clr.addEventListener("click", e => { e.stopPropagation(); clearSelection(); });
        overlap.append(clr);
      }
      canvasHost.append(overlap);
      const mr = canvasHost.getBoundingClientRect();
      const x = Math.max(12, Math.min(mr.width - overlap.offsetWidth - 12, pt.x + 8));
      const y = Math.max(12, Math.min(mr.height - overlap.offsetHeight - 48, pt.y + 4));
      overlap.style.left = Math.round(x) + "px";
      overlap.style.top = Math.round(y) + "px";
    }

    function ensureRenderer() {
      if (renderer) return true;
      if (unavailable || !models.length || !window.THREE || !THREE.TrackballControls) return false;
      try {
        renderer = new THREE.WebGLRenderer({ alpha: true, antialias: true, preserveDrawingBuffer: true });
        renderer.setPixelRatio(Math.min(devicePixelRatio || 1, 2)); renderer.setClearColor(0, 0);
        renderer.domElement.className = "rv-canvas";
        renderer.domElement.setAttribute("aria-label", "可旋转三维模型");
        scene = new THREE.Scene();
        camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.001, 10000);
        camera.up.set(0, 0, 1);
        camera.position.set(...HERMES_ISO_RAW);
        camera.lookAt(0, 0, 0);

        const shouldHandleWheel = event => canvasHost === modalModel || Boolean(event.ctrlKey);
        controls = createDfmCameraControls(camera, renderer.domElement, new THREE.Vector3(0, 0, 0), shouldHandleWheel, () => {
          cameraMotion = null;
          pauseRotation(false);
          updateOrthographicClipping(camera, modelBounds);
          syncDynamicContours();
          syncCompass();
          requestRender();
        });
        controls.addEventListener("change", () => {
          updateOrthographicClipping(camera, modelBounds);
          syncDynamicContours();
          syncCompass();
          requestRender();
        });

        // Hermes right-button gesture controller: right-drag blank -> radial view menu; right-click model -> issue menu.
        menuController = attachCanvasMenus(renderer.domElement, {
          hitTest(event) {
            const hits = raycastModelHits(event);
            if (!hits.length) return { model: false, faceIndices: [] };
            if (xrayEnabled) return { model: true, faceIndices: hits.map(h => h.faceIndex) };
            const nearDist = hits[0].distance;
            const tol = Math.max(modelRadius * 1e-3, 1e-4);
            return { model: true, faceIndices: hits.filter(h => h.distance <= nearDist + tol).map(h => h.faceIndex) };
          },
          onStart() { cameraMotion = null; pauseRotation(false); overlap?.remove(); overlap = null; },
          blocked() { return printing || destroyed || !canvasHost; },
          onMenu(menuState) { renderRadialMenu(menuState); },
          onCommand(command) { runViewCommand(command); },
          onObject(faceIndices, pt) {
            if (canvasHost?.id === "coverModel") return;
            showIssueMenu(issuesAtFaceIndices(faceIndices), pt, { isContextMenu: true });
          }
        });

        renderer.domElement.addEventListener("dblclick", () => { cameraMotion = null; standard("iso", true); }, events);
        let down = null;
        renderer.domElement.addEventListener("pointerdown", e => {
          if (e.button === 2) return;
          down = [e.clientX, e.clientY, e.button];
          cameraMotion = null;
          pauseRotation(false);
          if (overlap) { overlap.remove(); overlap = null; }
        }, events);
        renderer.domElement.addEventListener("pointerup", e => {
          if (e.button === 0 && down && down[2] === 0 && Math.hypot(e.clientX - down[0], e.clientY - down[1]) < 5) {
            pick(e);
          }
          down = null;
          pauseRotation(true);
        }, events);
        renderer.domElement.addEventListener("pointercancel", () => { down = null; pauseRotation(true); }, events);
        renderer.domElement.addEventListener("webglcontextlost", e => {
          e.preventDefault(); unavailable = true; detach(false);
          notice("此浏览器无法显示三维，请查看各页静态图");
        }, events);
        return true;
      } catch (_) { renderer?.dispose(); renderer = null; unavailable = true; return false; }
    }

    function cameraState() {
      return {
        position: camera.position.toArray(),
        target: controls.target.toArray(),
        up: camera.up.toArray(),
        quaternion: camera.quaternion.toArray(),
        zoom: camera.zoom,
        visibleHeight: (camera.top - camera.bottom) / Math.max(camera.zoom, 1e-9)
      };
    }
    function restoreCamera(value) {
      camera.position.fromArray(value.position);
      camera.up.fromArray(value.up);
      controls.target.fromArray(value.target);
      if (Array.isArray(value.quaternion) && value.quaternion.length === 4) {
        camera.quaternion.fromArray(value.quaternion);
      } else {
        camera.lookAt(controls.target);
      }
      camera.up.set(0, 1, 0).applyQuaternion(camera.quaternion).normalize();
      if (Number.isFinite(value.visibleHeight) && value.visibleHeight > 0) {
        setOrthographicVisibleHeight(camera, value.visibleHeight);
      } else {
        camera.zoom = value.zoom || 1;
        camera.updateProjectionMatrix();
      }
      updateOrthographicClipping(camera, modelBounds);
      controls.update();
      resizeDfmCameraControls(controls, camera, renderer.domElement);
      syncDynamicContours(true);
      syncCompass();
    }

    /* Hermes fit-to-window: recenter & rescale without changing current viewing direction or roll. */
    function fitWholeModel(animate = true) {
      if (!renderer || !modelBounds || modelBounds.isEmpty()) return false;
      const orientation = orthographicCameraOrientation(camera);
      const center = modelBounds.getCenter(new THREE.Vector3());
      const aspect = Math.max(1, (camera.right - camera.left) / Math.max(camera.top - camera.bottom, 1e-9));
      const visibleHeight = orthographicVisibleHeight(modelBounds, orientation, aspect, 1.14);
      const pose = poseFromState(orientation.direction, orientation.up, center, visibleHeight);
      animateToPose(pose, animate, 280);
      return true;
    }

    /* Hermes align-to-nearest-standard-view: snaps direction & roll, then fits whole model. */
    function alignNearestView(animate = true) {
      if (!renderer || !modelBounds || modelBounds.isEmpty()) return false;
      const snapped = nearestStandardPose(camera);
      const center = modelBounds.getCenter(new THREE.Vector3());
      const aspect = Math.max(1, (camera.right - camera.left) / Math.max(camera.top - camera.bottom, 1e-9));
      const visibleHeight = orthographicVisibleHeight(modelBounds, snapped, aspect, 1.14);
      const pose = poseFromState(snapped.direction, snapped.up, center, visibleHeight);
      animateToPose(pose, animate, 280);
      return true;
    }

    /* Hermes standard view (front/back/left/right/top/bottom/iso): exact direction + centered whole model fit. */
    function standard(name, animate = false) {
      if (!renderer || !modelBounds || modelBounds.isEmpty()) return;
      const orientation = standardCameraPose(name);
      const center = modelBounds.getCenter(new THREE.Vector3());
      const aspect = Math.max(1, (camera.right - camera.left) / Math.max(camera.top - camera.bottom, 1e-9));
      const visibleHeight = orthographicVisibleHeight(modelBounds, orientation, aspect, 1.14);
      const pose = poseFromState(orientation.direction, orientation.up, center, visibleHeight);
      animateToPose(pose, animate, 280);
    }

    /* Hermes dfm-viewer-focus (selectionCameraPose): raycast-scores unobstructed directions across
       weighted normal, top-4 area face clusters, radial vector, current direction, and ±XYZ, then fits. */
    function focusSelection(animate = true, issueNumbers = null) {
      if (!renderer || modelIndex < 0 || !modelPositions || !modelBounds) return false;
      const m = models[modelIndex];
      const wanted = new Set(issueNumbers || scopeNumbers());
      const triSet = new Set(m.highlights.filter(h => wanted.has(h.issue_number)).flatMap(h => h.triangles));
      if (!triSet.size) return false;

      const selBounds = new THREE.Box3();
      const weightedNormal = new THREE.Vector3();
      const clusters = new Map();
      const a = new THREE.Vector3(), b = new THREE.Vector3(), c = new THREE.Vector3();
      const ab = new THREE.Vector3(), ac = new THREE.Vector3(), nrm = new THREE.Vector3();

      for (const t of triSet) {
        const o = t * 9;
        a.set(modelPositions[o], modelPositions[o + 1], modelPositions[o + 2]);
        b.set(modelPositions[o + 3], modelPositions[o + 4], modelPositions[o + 5]);
        c.set(modelPositions[o + 6], modelPositions[o + 7], modelPositions[o + 8]);
        selBounds.expandByPoint(a).expandByPoint(b).expandByPoint(c);
        ab.subVectors(b, a); ac.subVectors(c, a);
        nrm.crossVectors(ab, ac);
        const area = nrm.length() / 2;
        if (area <= 1e-12) continue;
        nrm.normalize();
        weightedNormal.addScaledVector(nrm, area);
        const ck = `${Math.round(nrm.x * 4)},${Math.round(nrm.y * 4)},${Math.round(nrm.z * 4)}`;
        let cl = clusters.get(ck);
        if (!cl) { cl = { area: 0, largest: 0, normal: nrm.clone(), sample: new THREE.Vector3() }; clusters.set(ck, cl); }
        cl.area += area;
        if (area > cl.largest) {
          cl.largest = area;
          cl.normal.copy(nrm);
          cl.sample.copy(a).add(b).add(c).divideScalar(3);
        }
      }
      if (selBounds.isEmpty() || !clusters.size) return false;

      const target = selBounds.getCenter(new THREE.Vector3());
      const modelCenter = modelBounds.getCenter(new THREE.Vector3());
      const currentDirection = orthographicCameraOrientation(camera).direction;
      const samples = [...clusters.values()].sort((l, r) => r.area - l.area).slice(0, 4);

      const directions = [];
      for (const rawDir of [
        weightedNormal,
        ...samples.map(s => s.normal),
        target.clone().sub(modelCenter),
        currentDirection,
        new THREE.Vector3(0, 0, 1), new THREE.Vector3(0, 0, -1),
        new THREE.Vector3(1, 0, 0), new THREE.Vector3(-1, 0, 0),
        new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, -1, 0)
      ]) {
        if (rawDir.lengthSq() < 1e-12) continue;
        const cand = rawDir.clone().normalize();
        if (!directions.some(e => e.dot(cand) > 0.995)) directions.push(cand);
      }

      const tolerance = modelRadius * 1e-4;
      const rayDistance = modelRadius * 4 + tolerance;
      const ray = new THREE.Ray(), hit = new THREE.Vector3();
      const ta = new THREE.Vector3(), tb = new THREE.Vector3(), tc = new THREE.Vector3();
      let remainingTests = 250000;

      const isVisible = (direction, samplePt) => {
        const origin = samplePt.clone().addScaledVector(direction, rayDistance);
        ray.set(origin, direction.clone().negate());
        for (let bi = 0; bi < focusBlocks.length; bi++) {
          const blk = focusBlocks[bi];
          if (!ray.intersectBox(blk.box, hit) || origin.distanceTo(hit) > rayDistance + tolerance) continue;
          for (let t = blk.start; t < blk.end; t++) {
            if (--remainingTests < 0) return null;
            const o = t * 9;
            ta.set(modelPositions[o], modelPositions[o + 1], modelPositions[o + 2]);
            tb.set(modelPositions[o + 3], modelPositions[o + 4], modelPositions[o + 5]);
            tc.set(modelPositions[o + 6], modelPositions[o + 7], modelPositions[o + 8]);
            if (ray.intersectTriangle(ta, tb, tc, false, hit) && origin.distanceTo(hit) < rayDistance - tolerance) {
              return false;
            }
          }
        }
        return true;
      };

      let bestDirection = null, bestScore = -Infinity, bestExposed = 0;
      const wNormUnit = weightedNormal.lengthSq() > 1e-12 ? weightedNormal.clone().normalize() : new THREE.Vector3();
      for (const direction of directions) {
        let exposed = 0, totalArea = 0, exhausted = false;
        for (const s of samples) {
          const vis = isVisible(direction, s.sample);
          if (vis === null) { exhausted = true; break; }
          totalArea += s.area;
          if (vis) exposed += s.area * Math.abs(s.normal.dot(direction));
        }
        if (exhausted && bestDirection) break;
        const score = (totalArea ? exposed / totalArea : 0) * 10 + wNormUnit.dot(direction) * 0.3 + currentDirection.dot(direction) * 0.05;
        if (score > bestScore) { bestScore = score; bestDirection = direction; bestExposed = exposed; }
      }
      if (!bestDirection) return false;

      // Spec Rev-4 §5.5: if invisible from every direction (e.g. deep hole bottom), show hint beside x-ray switch without auto-enabling.
      occludedSelection = bestExposed <= 1e-6;
      syncXrayHintUI();

      const up = Math.abs(bestDirection.z) > 0.9999
        ? new THREE.Vector3(0, bestDirection.z > 0 ? 1 : -1, 0)
        : new THREE.Vector3(0, 0, 1);
      const aspect = Math.max(1, (camera.right - camera.left) / Math.max(camera.top - camera.bottom, 1e-9));
      const rawHeight = orthographicVisibleHeight(selBounds, { direction: bestDirection, up }, aspect, 1.38);
      const visibleHeight = Math.max(rawHeight, modelRadius * 0.44);
      const pose = poseFromState(bestDirection, up, target, visibleHeight);
      animateToPose(pose, animate, 320);
      return true;
    }

    /* Exact screenshot camera match (right-handed Hermes basis). */
    function matchEvidence(index) {
      const v = models[modelIndex]?.views.find(x => x.evidence_index === index);
      if (!v) { standard("iso", false); return; }
      const b = v.basis;
      const bu = new THREE.Vector3(...b.basis_u);
      const bv = new THREE.Vector3(...b.basis_v);
      const bd = new THREE.Vector3(...b.basis_d);
      const t = new THREE.Vector3(...v.target);
      const center = bu.clone().multiplyScalar(v.projected_center[0])
        .addScaledVector(bv, v.projected_center[1])
        .addScaledVector(bd, t.dot(bd));
      const r = canvasHost.getBoundingClientRect();
      const aspect = Math.max(1, r.width) / Math.max(1, r.height);
      const visibleHeight = Math.max(v.viewport[1], v.viewport[0] / aspect) / v.scale;
      const pose = poseFromState(bd, bv, center, visibleHeight);
      cameraMotion = null;
      applyPose(pose);
      requestRender();
    }

    function mountXraySwitch(target) {
      target.querySelector(".rv-xray-wrap")?.remove();
      const wrap = node("div", "rv-xray-wrap rv-screen");
      const hint = node("span", "rv-xray-hint", "所选问题被挡住，可打开穿透显示");
      hint.hidden = !(occludedSelection && !xrayEnabled);
      const btn = node("button", "rv-xray-toggle");
      btn.type = "button"; btn.setAttribute("role", "switch");
      btn.setAttribute("aria-checked", xrayEnabled ? "true" : "false");
      btn.setAttribute("aria-label", "穿透显示");
      btn.append(node("span", "rv-sw-track"), node("span", "", "穿透显示"));
      for (const el of [wrap, btn]) {
        el.addEventListener("pointerdown", e => e.stopPropagation());
        el.addEventListener("pointerup", e => e.stopPropagation());
        el.addEventListener("dblclick", e => e.stopPropagation());
      }
      btn.addEventListener("click", e => {
        e.stopPropagation();
        xrayEnabled = !xrayEnabled;
        xrayPrefs.set(target, xrayEnabled);
        applyXrayMode();
      });
      wrap.append(hint, btn);
      target.append(wrap);
      xrayWrap = wrap; xrayButton = btn; xrayHint = hint;
    }

    function attach(target, index, evidenceIndex, useEvidenceCamera = false) {
      if (printing || !target || index < 0 || !ensureRenderer()) return false;
      const switchedHost = canvasHost !== target;
      if (switchedHost) {
        detach(true);
        canvasHost = target;
        // Spec Rev-5 §3.1: keep static image visible until 3D geometry & first WebGL frame are ready (zero blank flash).
        renderer.domElement.style.visibility = "hidden";
        target.append(renderer.domElement);
      }
      geometry(index);
      resize();
      const old = savedCameras.get(target);
      if (useEvidenceCamera && Number.isInteger(evidenceIndex)) {
        matchEvidence(evidenceIndex);
      } else if (old && old.modelIndex === index && target !== modalModel) {
        restoreCamera(old.camera);
      } else {
        // Spec Rev-5 §3.1 & §5.2: Cover, overview & 3D modal open at Hermes default pose (1.25, -1.55, 1.05).
        const isoOrientation = standardCameraPose("iso");
        const center = modelBounds.getCenter(new THREE.Vector3());
        const aspect = Math.max(1, (camera.right - camera.left) / Math.max(camera.top - camera.bottom, 1e-9));
        const isoHeight = orthographicVisibleHeight(modelBounds, isoOrientation, aspect, 1.14);
        const isoPose = poseFromState(isoOrientation.direction, isoOrientation.up, center, isoHeight);
        const playIntro = !seenHosts.has(target) && (target.id === "coverModel" || target.id === "ovModel") && !reduced.matches && !printing;
        seenHosts.add(target);
        if (playIntro) {
          const introDir = new THREE.Vector3(0.45, -0.55, 1.85).normalize();
          const startPose = poseFromState(introDir, new THREE.Vector3(0, 0, 1), center, isoHeight * 1.16);
          applyPose(startPose);
          animateToPose(isoPose, true, 700);
        } else {
          cameraMotion = null;
          applyPose(isoPose);
        }
      }
      // Spec Rev-10 §3.1 & §5.5: Cover shows neutral part only (no x-ray switch, no highlights).
      // Overview & 3D modal default x-ray OFF unless user explicitly toggled it ON for this host.
      const isCoverHost = target.id === "coverModel";
      occludedSelection = false;
      if (isCoverHost) {
        xrayEnabled = false;
        target.querySelector(".rv-xray-wrap")?.remove();
        xrayWrap = null; xrayButton = null; xrayHint = null;
      } else {
        xrayEnabled = xrayPrefs.has(target) ? xrayPrefs.get(target) : false;
        mountXraySwitch(target);
      }
      syncScopeLargeUnion();
      applyXrayMode();
      syncDynamicContours(true);
      syncCompass();
      // Synchronously draw the first WebGL frame BEFORE swapping off the static placeholder image.
      renderer.render(scene, camera);
      renderer.domElement.style.visibility = "";
      target.classList.add("rv-active");
      pauseRotation(true);
      requestRender();
      return true;
    }

    function detach(cache) {
      if (!canvasHost) return;
      pauseRotation(false); cameraMotion = null; cancelAnimationFrame(renderFrame); renderFrame = 0;
      dismissRadialMenu();
      overlap?.remove(); overlap = null;
      const old = canvasHost;
      if (renderer && camera && controls) {
        savedCameras.set(old, { modelIndex, camera: cameraState() });
        if (cache && old !== modalModel && !printing) {
          old.querySelector(".rv-snapshot")?.remove();
          try {
            renderer.render(scene, camera);
            const im = node("img", "rv-snapshot"); im.alt = "上次查看角度的模型";
            im.src = renderer.domElement.toDataURL("image/png");
            old.append(im); old.classList.add("rv-cached"); snapshots.add(old);
          } catch (_) {}
        }
      }
      renderer?.domElement.remove();
      old.querySelector(".rv-xray-wrap")?.remove();
      xrayWrap = null; xrayButton = null; xrayHint = null;
      old.classList.remove("rv-active", "rv-hint-on");
      canvasHost = null;
    }

    function resize() {
      if (!renderer || !canvasHost) return;
      const r = canvasHost.getBoundingClientRect();
      const w = Math.max(1, r.width), h = Math.max(1, r.height);
      renderer.setSize(w, h, false);
      resizeOrthographicCamera(camera, w / h);
      resizeDfmCameraControls(controls, camera, renderer.domElement);
      requestRender();
    }

    function deduplicateHighlightTriangles() {
      // Repeated issues may refer to the same model triangles. Paint each kind once,
      // with the selected region first, so many faint backgrounds cannot turn opaque.
      // Keep the source geometry for picking/focus; only the shared front/back draw index changes.
      const usedByKind = new Map();
      const visible = overlaysFront.map((mesh, index) => ({ mesh, index }))
        .filter(item => item.mesh.visible)
        .sort((a, b) => b.mesh.material.opacity - a.mesh.material.opacity);
      for (const { mesh, index } of visible) {
        const kind = mesh.userData.kind;
        if (!usedByKind.has(kind)) usedByKind.set(kind, new Set());
        const used = usedByKind.get(kind), triangles = mesh.userData.triangles;
        const attribute = mesh.geometry.index;
        let count = 0, changed = false;
        for (let local = 0; local < triangles.length; local++) {
          const global = triangles[local];
          if (used.has(global)) continue;
          used.add(global);
          for (let vertex = 0; vertex < 3; vertex++) {
            const value = local * 3 + vertex;
            if (attribute.array[count] !== value) { attribute.array[count] = value; changed = true; }
            count++;
          }
        }
        if (changed) attribute.needsUpdate = true;
        mesh.geometry.setDrawRange(0, count);
        if (!count) {
          mesh.visible = false;
          if (overlaysBack[index]) overlaysBack[index].visible = false;
        }
      }
    }

    function updateHighlights() {
      // Spec Rev-10 §3.1: Cover displays the neutral part only — zero highlights or outlines.
      if (canvasHost?.id === "coverModel") {
        for (let i = 0; i < overlaysFront.length; i++) {
          overlaysFront[i].visible = false;
          if (overlaysBack[i]) overlaysBack[i].visible = false;
        }
        if (largeUnionFront) largeUnionFront.visible = false;
        if (largeUnionBack) largeUnionBack.visible = false;
        if (largeUnionOutlineFront) largeUnionOutlineFront.visible = false;
        if (largeUnionOutlineBack) largeUnionOutlineBack.visible = false;
        if (fieldMesh) fieldMesh.visible = false;
        requestRender();
        return;
      }
      syncScopeLargeUnion();
      const sel = activeSelection();
      const scoped = new Set(scopeNumbers()), allowed = new Set(visibleNumbers());
      const hideExact = hiddenKinds.has("exact"), hideRange = hiddenKinds.has("range");
      const fieldActiveIssues = fieldMesh && scalarIndex >= 0 ? new Set(models[modelIndex]?.fields?.[scalarIndex]?.issue_numbers || []) : null;
      const anyVisibleLarge = !hideRange && !fieldActiveIssues && overlaysFront.some(m => allowed.has(m.userData.issueNumber) && m.userData.largeRange);

      if (largeUnionFront) largeUnionFront.visible = !sel && anyVisibleLarge;
      if (largeUnionBack) largeUnionBack.visible = xrayEnabled && !sel && anyVisibleLarge;
      if (largeUnionOutlineFront) {
        largeUnionOutlineFront.visible = anyVisibleLarge;
        largeUnionOutlineFront.material.opacity = sel ? 0.18 : 0.92;
      }
      if (largeUnionOutlineBack) {
        largeUnionOutlineBack.visible = xrayEnabled && anyVisibleLarge;
        largeUnionOutlineBack.material.opacity = sel ? 0.09 : 0.44;
      }

      for (let i = 0; i < overlaysFront.length; i++) {
        const mf = overlaysFront[i], mb = overlaysBack[i];
        const n = mf.userData.issueNumber, isLarge = mf.userData.largeRange;
        const kindHidden = mf.userData.kind === "exact" ? hideExact : hideRange;
        const coveredByField = Boolean(fieldActiveIssues && fieldActiveIssues.has(n));
        const show = allowed.has(n) && !kindHidden && !coveredByField;
        if (!show) {
          mf.visible = false;
          if (mb) mb.visible = false;
          continue;
        }
        let vis = false, opacity = 0.72;
        if (sel) {
          const hit = scoped.has(n);
          vis = hit || !isLarge;
          opacity = hit ? (isLarge ? 0.62 : 0.85) : 0.12;
        } else {
          vis = !isLarge;
          opacity = 0.72;
        }
        mf.visible = vis;
        mf.material.opacity = opacity;
        if (mb) {
          mb.visible = xrayEnabled && vis;
          // Spec Rev-4 §5.5: occluded highlights painted at half concentration when X-ray is ON.
          mb.material.opacity = opacity * 0.5;
        }
      }
      deduplicateHighlightTriangles();
      requestRender();
    }

    function pick(event) {
      if (!modal || !baseMesh) return;
      const hits = raycastModelHits(event);
      overlap?.remove(); overlap = null;
      if (!hits.length) {
        // Spec Rev-4 §5.5: clicking blank canvas cancels selection.
        if (modalSelected) clearSelection();
        return;
      }
      const nearDist = hits[0].distance;
      const tol = Math.max(modelRadius * 1e-3, 1e-4);
      const faceIndices = xrayEnabled ? hits.map(h => h.faceIndex) : hits.filter(h => h.distance <= nearDist + tol).map(h => h.faceIndex);
      const numbers = issuesAtFaceIndices(faceIndices);
      if (!numbers.length) return;
      if (numbers.length === 1) { selectIssue(numbers[0], false); return; }
      const mr = modalModel.getBoundingClientRect();
      showIssueMenu(numbers, { x: event.clientX - mr.left, y: event.clientY - mr.top }, { isContextMenu: false });
    }

    /* Spec Rev-4 §5.5 (Item #10): measured quantity name; constant values paint no colors. */
    function setField(index) {
      scalarMenu?.remove(); scalarMenu = null;
      scalarIndex = index;
      if (fieldMesh) { scene.remove(fieldMesh); fieldMesh.geometry.dispose(); fieldMesh.material.dispose(); fieldMesh = null; }
      scalarLegend?.remove(); scalarLegend = null;
      const m = models[modelIndex], field = m?.fields[index];
      if (field) {
        const fmt = v => { const rounded = Number(v.toFixed(field.unit === "°" ? 1 : 2)); return v !== 0 && rounded === 0 ? v.toExponential(2) : String(rounded); };
        const unitSuffix = field.unit ? (field.unit === "°" || field.unit === "%" ? field.unit : " " + field.unit) : "";
        const isConstant = Math.abs(field.max - field.min) < 1e-12;
        scalarLegend = node("div", "rv-field-legend");
        if (isConstant) {
          // All values identical: do NOT paint vertex colors.
          scalarLegend.append(
            document.createTextNode(`数值分布：${field.name}　全部为 `),
            node("span", "num", `${fmt(field.min)}${unitSuffix}`)
          );
        } else {
          const positions = [], colors = [];
          const srcPos = modelPositions || m.positions;
          for (const cell of field.values) {
            const o = cell.triangle * 9;
            positions.push(
              srcPos[o], srcPos[o + 1], srcPos[o + 2],
              srcPos[o + 3], srcPos[o + 4], srcPos[o + 5],
              srcPos[o + 6], srcPos[o + 7], srcPos[o + 8]
            );
            const fraction = (cell.value - field.min) / (field.max - field.min);
            const c = new THREE.Color().setRGB(0.88 - 0.84 * fraction, 0.93 - 0.69 * fraction, 0.98 - 0.41 * fraction);
            for (let n = 0; n < 3; n++) colors.push(c.r, c.g, c.b);
          }
          const g = new THREE.BufferGeometry();
          g.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
          g.setAttribute("color", new THREE.Float32BufferAttribute(colors, 3));
          fieldMesh = new THREE.Mesh(g, new THREE.MeshBasicMaterial({
            vertexColors: true, side: THREE.FrontSide,
            depthTest: true, depthFunc: THREE.LessEqualDepth, depthWrite: false,
            polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -6
          }));
          fieldMesh.renderOrder = 4;
          scene.add(fieldMesh);
          scalarLegend.append(
            document.createTextNode(`数值分布：${field.name} `),
            node("span", "num", `${fmt(field.min)}–${fmt(field.max)}${unitSuffix}`),
            node("span", "grad"),
            document.createTextNode("颜色表示数值大小，不表示是否合格")
          );
        }
        modalModel.append(scalarLegend);
      }
      if (scalarButton) scalarButton.textContent = field ? "关闭数值分布" : "数值分布 ▾";
      updateHighlights();
      requestRender();
    }

    function notice(text) {
      if (modalInfo) { modalInfo.replaceChildren(node("span", "rv-muted", text)); }
      else { const p = node("div", "rv-notice rv-screen", text); document.body.append(p); setTimeout(() => p.remove(), 5000); }
    }

    /* Spec Rev-4 §5.5 (Item #9): facts wrap cleanly in .rv-info-main; detail link stays pinned at right end. */
    function renderModalInfo(n) {
      if (!modalInfo) return;
      modalInfo.replaceChildren();
      const i = issues.get(n);
      if (!i) { modalInfo.append(node("span", "rv-muted", "点击左侧列表或模型高亮区域查看问题位置与事实；右键空白处拖出视图菜单")); return; }
      const main = node("div", "rv-info-main");
      const ident = node("div", "rv-info-ident");
      ident.append(node("span", "rv-info-part", i.part_name), node("span", "rv-info-check", i.check_name));
      main.append(node("span", "rv-pn-lg", number(n)), ident);
      for (const m of list(i.measured).slice(0, 2)) {
        const f = node("span", "rv-info-fact", m.label || "实测");
        f.append(node("b", "", m.text ?? m.value ?? "—"));
        main.append(f);
      }
      if (i.requirement_text) {
        const r = node("span", "rv-info-fact", "要求");
        r.append(node("b", "", i.requirement_text));
        main.append(r);
      }
      const locKind = i.location?.kind;
      const loc = node("span", "rv-legend");
      if (locKind === "exact" || locKind === "range") loc.append(node("i", locKind === "exact" ? "x" : "p"));
      loc.append(document.createTextNode(locKind === "exact" ? "准确位置" : locKind === "range" ? "所在范围" : "未标出"));
      main.append(loc);
      modalInfo.append(main);
      const pageIdx = planPage("issue", n);
      if (Number.isInteger(pageIdx) && pageIdx >= 0) {
        const actionWrap = node("div", "rv-info-action");
        const go = makeBtn(`查看详情 · 第 ${pageIdx + 1} 页`, () => { close(); scrollToIssueCard(n); }, "rv-pri");
        actionWrap.append(go);
        modalInfo.append(actionWrap);
      }
    }

    function selectIssue(n, move = true) {
      const i = issues.get(n); if (!i) return;
      modalSelected = { issueNumber: n, categoryNumber: i.primary_category_number, numbers: [n], title: i.part_name + " · " + i.check_name };
      occludedSelection = false; syncXrayHintUI();
      emit(); updateHighlights();
      if (modal) {
        const idx = issueModel(n);
        if (idx >= 0) {
          if (idx !== modelIndex) attach(modalModel, idx, undefined, false);
          if (move) focusSelection(true, [n]);
        }
        modalList.querySelectorAll("[data-issue-number]").forEach(b => b.classList.toggle("rv-selected", Number(b.dataset.issueNumber) === n));
        renderModalInfo(n);
        if (scalarButton) scalarButton.disabled = !models[modelIndex]?.fields.some(f => f.issue_numbers.includes(n));
        setField(-1);
      }
    }

    function refreshList() {
      if (!modal) return;
      modalList.replaceChildren();
      const ns = visibleNumbers();
      modalList.append(node("p", "rv-list-head", `${filterCategory ? cats.get(filterCategory)?.name : "全部"} · ${ns.length} 个问题`));
      ns.forEach(n => {
        const located = issueModel(n) >= 0;
        const desc = disambiguatedDescriptor(n, ns);
        const b = node("button", "rv-list-item" + (located ? "" : " rv-unlocated") + (modalSelected?.issueNumber === n ? " rv-selected" : ""));
        b.type = "button"; b.dataset.issueNumber = String(n); b.title = desc.title;
        b.append(node("span", "rv-pn", number(n)));
        appendIssueText(b, desc);
        b.addEventListener("click", () => selectIssue(n, true));
        modalList.append(b);
      });
    }

    function syncModalCategorySeg() {
      if (!modalCatSeg) return;
      modalCatSeg.querySelectorAll("button").forEach(b => {
        const val = b.dataset.cat ? Number(b.dataset.cat) : null;
        const on = val === filterCategory;
        b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on));
      });
    }

    function open(value = {}) {
      opener = value.opener || document.activeElement;
      if (!models.length) { notice(D.report?.viewer_omitted ? "未内嵌三维模型（文件体积限制）" : "本次分析没有三维数据"); return false; }
      if (!ensureRenderer()) { notice("此浏览器无法显示三维，请查看各页静态图"); return false; }
      if (!modal) {
        modal = node("div", "rv-modal rv-screen"); modal.dataset.reportTransient = "viewer-modal";
        modal.setAttribute("role", "dialog"); modal.setAttribute("aria-modal", "true"); modal.setAttribute("aria-label", "三维查看");
        const panel = node("section", "rv-panel"), bar = node("header", "rv-toolbar"), body = node("div", "rv-body");
        modal.append(panel); panel.append(bar, body);
        bar.append(node("span", "rv-toolbar-title", "三维查看"));
        modalCatSeg = node("span", "rv-seg"); modalCatSeg.setAttribute("role", "group"); modalCatSeg.setAttribute("aria-label", "按风险类别筛选");
        const addCatBtn = (catNum, label) => {
          const b = node("button", catNum === null ? "on" : "", label); b.type = "button";
          if (catNum !== null) b.dataset.cat = String(catNum);
          b.addEventListener("click", () => {
            filterCategory = catNum; modalSelected = null; occludedSelection = false; syncXrayHintUI();
            syncModalCategorySeg(); refreshList(); updateHighlights(); setField(-1);
            if (scalarButton) scalarButton.disabled = true;
            renderModalInfo(null); emit();
          });
          modalCatSeg.append(b);
        };
        addCatBtn(null, "全部");
        for (const c of cats.values()) {
          if (list(c.issue_numbers).length) addCatBtn(c.number, c.name.replace(/类风险$/, ""));
        }
        bar.append(modalCatSeg);

        const lg = node("span", "rv-legend");
        const s1 = node("span"); s1.append(node("i", "x"), document.createTextNode("准确位置"));
        const s2 = node("span"); s2.append(node("i", "p"), document.createTextNode("所在范围"));
        lg.append(s1, s2);
        wireLegendContainer(lg, abort.signal);
        bar.append(lg, node("span", "rv-spacer"));

        scalarButton = makeBtn("数值分布 ▾", () => {
          const indices = models[modelIndex].fields.map((f, i) => f.issue_numbers.includes(modalSelected?.issueNumber) ? i : -1).filter(i => i >= 0);
          if (indices.length < 2) { setField(scalarIndex < 0 ? (indices[0] ?? -1) : -1); return; }
          scalarMenu?.remove();
          scalarMenu = node("div", "rv-overlap rv-field-menu");
          scalarMenu.style.right = "16px"; scalarMenu.style.top = "12px";
          scalarMenu.append(makeBtn("关闭数值分布", () => setField(-1)));
          indices.forEach(i => {
            const f = models[modelIndex].fields[i];
            scalarMenu.append(makeBtn(f.name + (f.unit ? " · " + f.unit : ""), () => setField(i)));
          });
          modalModel.append(scalarMenu);
        });
        scalarButton.disabled = true;

        const resetBtn = makeBtn("复位", () => standard("iso", true));

        // Standard views dropdown menu matching Hermes names & directions.
        const viewWrap = node("div", "rv-menu-wrap");
        viewBtn = makeBtn("标准视图 ▾", e => {
          e.stopPropagation();
          if (!viewMenu) return;
          viewMenu.hidden = !viewMenu.hidden;
          viewBtn.setAttribute("aria-expanded", String(!viewMenu.hidden));
        });
        viewBtn.setAttribute("aria-haspopup", "menu"); viewBtn.setAttribute("aria-expanded", "false");
        viewMenu = node("div", "rv-dropdown"); viewMenu.setAttribute("role", "menu"); viewMenu.hidden = true;
        for (const [k, label] of STD_VIEWS) {
          const opt = node("button", "", label); opt.type = "button"; opt.setAttribute("role", "menuitem"); opt.dataset.stdView = k;
          opt.addEventListener("click", () => { viewMenu.hidden = true; viewBtn.setAttribute("aria-expanded", "false"); standard(k, true); });
          viewMenu.append(opt);
        }
        viewWrap.append(viewBtn, viewMenu);

        const focusBtn = makeBtn("对准选中", () => { if (modalSelected) focusSelection(true, modalSelected.numbers); });
        const closeBtn = makeBtn("✕", () => close(), "rv-ghost rv-close"); closeBtn.setAttribute("aria-label", "关闭三维窗口");
        bar.append(scalarButton, resetBtn, viewWrap, focusBtn, closeBtn);

        modalList = node("nav", "rv-list"); modalList.setAttribute("aria-label", "问题列表");
        modalModel = node("div", "rv-model");

        // Hermes DfmViewCompass at bottom-left of 3D modal (Spec Rev-4 §5.2).
        const compassHost = node("div", "rv-compass-host rv-screen");
        const compass = node("span", "dfm-view-compass dfm-view-menu-theme");
        compass.setAttribute("role", "img"); compass.setAttribute("aria-label", "三维方位提示"); compass.title = "当前模型方位";
        const builtCube = buildViewCubeEl(undefined, true);
        compassCubeEl = builtCube.cube;
        compass.append(builtCube.space);
        compassHost.append(compass);
        modalModel.append(compassHost);

        body.append(modalList, modalModel);
        modalInfo = node("footer", "rv-info"); panel.append(modalInfo);
        document.body.append(modal);
        originalOverflow = document.body.style.overflow; document.body.style.overflow = "hidden";
        modal.addEventListener("click", e => {
          if (e.target === modal) { close(); return; }
          if (viewMenu && !viewMenu.hidden && !e.target.closest(".rv-menu-wrap")) { viewMenu.hidden = true; viewBtn?.setAttribute("aria-expanded", "false"); }
          if (overlap && !e.target.closest(".rv-overlap") && e.target !== renderer?.domElement) { overlap.remove(); overlap = null; }
        });
        modal.addEventListener("keydown", e => {
          if (e.key === "Escape") {
            if (radialMenuEl) { e.preventDefault(); dismissRadialMenu(); return; }
            if (overlap) { e.preventDefault(); overlap.remove(); overlap = null; return; }
            e.preventDefault(); close();
          }
          if (e.key === "Tab") {
            const focus = [...modal.querySelectorAll("button:not(:disabled),a[href]")].filter(el => el.offsetParent !== null);
            const first = focus[0], last = focus.at(-1);
            if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus(); }
            else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus(); }
          }
        });
      }
      filterCategory = value.categoryNumber || null;
      modalSelected = null;
      syncModalCategorySeg();
      refreshList();
      const useEvidence = Number.isInteger(value.evidenceIndex);
      const idx = useEvidence ? modelForImage(value.evidenceIndex) : issueModel(value.issueNumber);
      attach(modalModel, idx < 0 ? 0 : idx, value.evidenceIndex, useEvidence);
      if (value.issueNumber) selectIssue(value.issueNumber, !useEvidence);
      else renderModalInfo(null);
      modal.querySelector(".rv-close")?.focus();
      return true;
    }

    function close() {
      if (!modal) return;
      setField(-1); detach(false);
      modal.remove(); modal = null; modalModel = null; modalInfo = null; modalList = null; modalCatSeg = null;
      overlap = null; compassCubeEl = null; scalarButton = null; viewMenu = null; viewBtn = null; modalSelected = null; filterCategory = null;
      document.body.style.overflow = originalOverflow;
      if (opener?.isConnected) opener.focus();
      emit();
      if (!printing) activateVisible();
    }

    /* ---------- Static Fallback & Category Page Linked Highlighting (Spec Rev-4 §1.8) ---------- */
    function resolveEvidenceSrc(ev) {
      if (!ev) return "";
      const light = ev.data_uri ?? D.image_assets?.[ev.image_asset];
      const dark = ev.data_uri_dark ?? D.image_assets?.[ev.dark_image_asset];
      return (isDarkTheme && dark) ? dark : (light || "");
    }

    const hoverImgCache = new Map();
    function loadHoverImage(src) {
      if (!src) return Promise.resolve(null);
      let cached = hoverImgCache.get(src);
      if (!cached) {
        cached = new Promise(resolve => {
          const img = new Image();
          img.onload = () => resolve(img);
          img.onerror = () => resolve(null);
          img.src = src;
        });
        hoverImgCache.set(src, cached);
      }
      return cached;
    }

    function drawHoverCanvas(canvas, baseSrc, maskList, edgeSrc) {
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      Promise.all([
        loadHoverImage(baseSrc),
        loadHoverImage(edgeSrc),
        ...maskList.map(item => loadHoverImage(item.src).then(img => ({ img, bbox: item.bbox }))),
      ]).then(([baseImg, edgeImg, ...masks]) => {
        if (!canvas.isConnected) return;
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        if (baseImg) ctx.drawImage(baseImg, 0, 0, canvas.width, canvas.height);
        for (const entry of masks) {
          if (!entry.img) continue;
          const [bx, by, bw, bh] = entry.bbox;
          ctx.drawImage(entry.img, bx, by, bw, bh);
        }
        if (edgeImg) ctx.drawImage(edgeImg, 0, 0, canvas.width, canvas.height);
      });
    }

    function updateStatic() {
      const sel = activeSelection();
      const numbers = new Set(sel?.numbers || []);
      const onCategory = sel && sel.source === "category";
      host.querySelectorAll("[data-check-block]").forEach(block => {
        const [c, i] = block.dataset.checkBlock.split(":").map(Number), check = cats.get(c)?.checks?.[i];
        const relevant = list(check?.issue_numbers).some(n => numbers.has(n));
        block.classList.toggle("rv-block-highlight", Boolean(onCategory && relevant));
        block.querySelectorAll(".cp,[data-p]").forEach(n => {
          const values = String(n.dataset.refIndex || n.dataset.p || '').split(/\s+/).map(Number);
          const matched = values.some(value => numbers.has(value));
          n.classList.toggle("rv-dim", Boolean(onCategory && !matched));
          n.classList.toggle("rv-highlight", Boolean(onCategory && matched));
        });
      });
      host.querySelectorAll(".rv-static-selection,.rv-hover-image").forEach(n => {
        if (!n.closest('[data-page-kind="issue-map"]')) n.remove();
      });
      host.querySelectorAll("img[data-evidence]").forEach(im => {
        if (im.closest('[data-page-kind="issue-map"]')) return;
        const box = im.parentElement;
        const isOverviewImg = box?.id === "ovModel" || box?.id === "coverModel";
        const relevantSel = isOverviewImg ? (ovHover || ovPin) : (onCategory ? catHover : null);
        const ev = D.evidence?.[Number(im.dataset.evidence)];
        const hoverMap = ev?.hover_image_indices;
        const hoverLayers = ev?.hover_layers;
        const targetNums = [...new Set(relevantSel?.numbers || [])].sort((a, b) => a - b);
        const scopeKey = targetNums.join(",");

        // Spec Rev-5 §1.8: composite same-camera z-buffered cropped masks on Canvas (zero SVG triangle projection!).
        if (relevantSel && hoverLayers && hoverLayers.items && targetNums.length) {
          const matchedItems = targetNums.map(n => hoverLayers.items[String(n)]).filter(Boolean);
          if (matchedItems.length) {
            im.classList.remove("rv-dim");
            const [vw, vh] = hoverLayers.viewport || [1600, 1067];
            const canvas = node("canvas", "image rv-hover-image rv-screen");
            canvas.width = vw; canvas.height = vh;
            box.insertBefore(canvas, box.querySelector(".marker-layer") || null);
            const baseSrc = hoverLayers.base_uri ?? D.image_assets?.[hoverLayers.base_asset];
            const edgeSrc = hoverLayers.edge_uri ?? D.image_assets?.[hoverLayers.edge_asset];
            const maskList = matchedItems.map(it => ({
              src: it.data_uri ?? D.image_assets?.[it.asset],
              bbox: it.bbox || [0, 0, vw, vh],
            })).filter(it => it.src);
            drawHoverCanvas(canvas, baseSrc, maskList, edgeSrc);
            return;
          }
        }
        // Legacy pre-rendered full-frame z-buffered hover raster (for older saved reports).
        if (relevantSel && hoverMap && Object.prototype.hasOwnProperty.call(hoverMap, scopeKey)) {
          im.classList.remove("rv-dim");
          const hoverEv = D.evidence?.[hoverMap[scopeKey]];
          const src = resolveEvidenceSrc(hoverEv);
          if (src) {
            const ovImg = node("img", "image rv-hover-image rv-screen");
            ovImg.alt = ""; ovImg.src = src;
            box.insertBefore(ovImg, box.querySelector(".marker-layer") || null);
          }
          return;
        }
        // Fallback only for synthetic fixtures / no-WebGL overview without pre-rendered hover rasters (never draws triangle wireframes).
        const hasRegions = list(ev?.regions).length > 0;
        im.classList.toggle("rv-dim", Boolean(relevantSel && hasRegions));
        if (!relevantSel || !hasRegions) return;
        const rect = im.getBoundingClientRect();
        if (rect.bottom <= 0 || rect.top >= innerHeight || rect.right <= 0 || rect.left >= innerWidth) return;
        const targetSet = new Set(targetNums);
        const matched = list(ev.regions).filter(r => targetSet.has(r.issue_number));
        if (!matched.length) return;
        const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
        svg.classList.add("rv-static-selection");
        svg.setAttribute("viewBox", `0 0 ${(ev.viewport || [1600, 1067]).join(" ")}`);
        svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
        const clipPaths = matched.flatMap(r => r.paths);
        if (clipPaths.length) {
          const defs = document.createElementNS(ns, "defs"), clip = document.createElementNS(ns, "clipPath"), picture = document.createElementNS(ns, "image");
          clip.id = "rv-mask-" + Number(im.dataset.evidence) + "-" + Math.random().toString(36).slice(2);
          const path = document.createElementNS(ns, "path"); path.setAttribute("d", clipPaths.join(" "));
          clip.append(path); defs.append(clip);
          picture.setAttribute("href", im.src); picture.setAttribute("width", ev.viewport?.[0] || 1600); picture.setAttribute("height", ev.viewport?.[1] || 1067);
          picture.setAttribute("clip-path", `url(#${clip.id})`);
          svg.append(defs, picture);
        }
        box.append(svg);
      });
      host.querySelectorAll(".marker-layer").forEach(svg => {
        if (svg.closest('[data-page-kind="issue-map"]')) return;
        const image = svg.parentElement?.querySelector("img[data-evidence]"), ev = D.evidence?.[Number(image?.dataset.evidence)];
        const isOverviewImg = svg.parentElement?.id === "ovModel" || svg.parentElement?.id === "coverModel";
        const relevantSel = isOverviewImg ? (ovHover || ovPin) : (onCategory ? catHover : null);
        // Overview groups show their full spatial extent without a wall of labels.
        // Keep the mask/mesh selection independent; other pages retain their markers.
        svg.classList.toggle("rv-group-unlabeled", Boolean(svg.parentElement?.id === "ovModel" && relevantSel));
        const targetNums = new Set(relevantSel?.numbers || []);
        const groups = [...svg.querySelectorAll(":scope > g.mkg")];
        if (groups.length) {
          const activeGroupIds = new Set();
          groups.forEach(g => {
            const num = Number(g.dataset.p);
            if (targetNums.has(num) && g.dataset.groupId !== undefined) activeGroupIds.add(g.dataset.groupId);
          });
          groups.forEach(g => {
            const num = Number(g.dataset.p);
            const hit = targetNums.has(num);
            const grpHit = g.dataset.groupId !== undefined && activeGroupIds.has(g.dataset.groupId);
            g.querySelectorAll(".mk,.mkt").forEach(n => {
              n.classList.toggle("rv-dim", Boolean(relevantSel && !hit));
              n.classList.toggle("rv-highlight", Boolean(relevantSel && hit));
            });
            g.querySelectorAll(".ldr,.anc").forEach(n => {
              n.classList.toggle("rv-dim", Boolean(relevantSel && !(hit || grpHit)));
              n.classList.toggle("rv-highlight", Boolean(relevantSel && (hit || grpHit)));
            });
          });
        } else {
          list(ev?.markers).forEach((m, i) => {
            [...svg.children].slice(i * 4, i * 4 + 4).forEach(n => {
              n.classList.toggle("rv-dim", Boolean(relevantSel && !targetNums.has(m.number)));
              n.classList.toggle("rv-highlight", Boolean(relevantSel && targetNums.has(m.number)));
            });
          });
        }
      });
    }

    /* ---------- Overview Floating Detail Card (.tipc, Spec 5.3) & Matrix ---------- */
    function tipClass(st) {
      if (st === "fail") return "f";
      if (st === "incomplete" || st === "indeterminate") return "i";
      if (st === "pass") return "ok";
      if (st === "unsupported") return "u";
      if (st === "ref") return "r";
      return "ok";
    }
    function renderTipCard(cellEntry, isPinned) {
      if (!tipCard || !overviewStage || !overviewWrap) return;
      if (!cellEntry) { tipCard.classList.remove("on", "pin"); return; }
      const sc = cellEntry.scope;
      tipCard.replaceChildren();
      const head = node("div", "tt-h");
      head.append(node("b", "", sc.title), node("span", "s2 " + tipClass(sc.displayState || sc.state), states[sc.displayState || sc.state] || ""));
      tipCard.append(head);
      const catNames = list(sc.categoryNumbers).length ? sc.categoryNumbers.map(cn => cats.get(cn)?.name).filter(Boolean).join(" · ") : (cats.get(sc.categoryNumber)?.name || "");
      if (catNames) tipCard.append(node("div", "tt-c", catNames));
      const counts = sc.counts || {}, total = stateKeys.reduce((s, k) => s + (counts[k] || 0), 0);
      if (total > 0) {
        const bar = node("div", "tt-bar");
        const barCls = { fail: "f", indeterminate: "i", pass: "p", not_applicable: "n" };
        stateKeys.forEach(k => { if (!counts[k]) return; const seg = node("i", barCls[k]); seg.style.flex = String(counts[k]); bar.append(seg); });
        tipCard.append(bar);
        const parts = stateKeys.filter(k => counts[k]).map(k => `${evalLabels[k]} ${counts[k]}`);
        tipCard.append(node("div", "tt-l", `判定 ${total} 次：${parts.join(" · ")}`));
      }
      if (sc.state === "incomplete" && !total) {
        const reasons = list(D.gap_groups).filter(g => list(sc.gapNumbers).includes(g.number)).map(g => g.reason);
        if (reasons.length) tipCard.append(node("div", "tt-l", [...new Set(reasons)].join("；")));
      }
      if (sc.state === "unsupported") tipCard.append(node("div", "tt-l", "当前版本不能自动计算，与本次模型无关。"));
      if (sc.refCategoryNumber) tipCard.append(node("div", "tt-l", `这项检查同属${cats.get(sc.refCategoryNumber)?.name || "其他类别"}，详情在那一章。`));
      const issuePage = sc.numbers.length ? planPage("issue", sc.numbers[0]) : undefined;
      const gapPage = !sc.numbers.length ? list(sc.gapNumbers).map(n => planPage("gap", n)).find(x => Number.isInteger(x) && x >= 0) : undefined;
      const targetPage = Number.isInteger(issuePage) && issuePage >= 0 ? issuePage : gapPage;
      if (Number.isInteger(targetPage) && targetPage >= 0) {
        const foot = node("div", "tt-f");
        const a = node("a", "", `${Number.isInteger(issuePage) ? "详情" : "见缺口页"} 第 ${targetPage + 1} 页 →`);
        a.href = "#report-page-" + (targetPage + 1);
        a.addEventListener("click", e => {
          e.preventDefault();
          if (Number.isInteger(issuePage) && sc.numbers.length) scrollToIssueCard(sc.numbers[0]);
          else document.getElementById("report-page-" + (targetPage + 1))?.scrollIntoView({ block: "start", behavior: reduced.matches ? "instant" : "smooth" });
        });
        foot.append(a); tipCard.append(foot);
      }
      const sr = overviewStage.getBoundingClientRect(), cr = cellEntry.node.getBoundingClientRect();
      const wasVisible = tipCard.classList.contains("on");
      if (!wasVisible) tipCard.style.transition = "none";
      const tipW = tipCard.offsetWidth || 250, tipH = tipCard.offsetHeight || 130;
      let x = cr.right - sr.left + 10;
      if (x + tipW > sr.width - 8) x = cr.left - sr.left - tipW - 10;
      x = Math.max(8, Math.min(sr.width - tipW - 8, x));
      let y = cr.top - sr.top - 8;
      y = Math.max(8, Math.min(sr.height - tipH - 8, y));
      tipCard.style.transform = `translate(${Math.round(x)}px,${Math.round(y)}px)`;
      if (!wasVisible) { void tipCard.offsetWidth; tipCard.style.transition = ""; }
      tipCard.classList.add("on");
      tipCard.classList.toggle("pin", Boolean(isPinned));
    }

    let lastOverviewKey = "";
    function renderOverview(flyCamera = false) {
      if (!overviewWrap) return;
      const sel = ovHover || ovPin;
      const key = sel ? `${sel.key}|pin:${ovPin?.key || ""}|grp:${groupMode}` : `none|grp:${groupMode}`;
      const changedKey = key !== lastOverviewKey;
      lastOverviewKey = key;
      overviewWrap.classList.toggle("dimming", Boolean(sel));
      cells.forEach(entry => {
        const s = entry.scope;
        const on = Boolean(sel && (
          (sel.kind === "check" && (s.key === sel.key || (s.selectionKey !== undefined && s.selectionKey === sel.selectionKey))) ||
          (sel.kind === "category" && s.categoryNumber === sel.categoryNumber) ||
          (sel.kind === "status" && s.groupState === sel.statusKey)
        ));
        entry.node.classList.toggle("on", on);
        entry.node.classList.toggle("hl", Boolean(sel && sel.kind === "check" && s.key === sel.key));
      });
      categoryLabels.forEach(lbl => {
        const cn = Number(lbl.dataset.categoryNumber);
        const on = Boolean(sel && !groupMode && ((sel.kind === "category" && sel.categoryNumber === cn) || (sel.kind === "check" && sel.categoryNumber === cn)));
        lbl.classList.toggle("pill", on);
        catStrips.get(cn)?.classList.toggle("on", Boolean(sel && !groupMode && sel.kind === "category" && sel.categoryNumber === cn));
      });
      statusHeadings.forEach(hd => {
        const sk = hd.dataset.statusKey;
        const on = Boolean(sel && groupMode && ((sel.kind === "status" && sel.statusKey === sk) || (sel.kind === "check" && sel.groupState === sk)));
        hd.classList.toggle("pill", on);
      });
      const totals = D.counts?.evaluations || {};
      kpis.forEach((kp, i) => {
        const k = stateKeys[i], val = kp.querySelector(".val"), bar = kp.querySelector(".kb i");
        if (!val) return;
        if (!originalKpis.has(kp)) originalKpis.set(kp, { html: val.innerHTML });
        if (sel) {
          const part = sel.counts?.[k] || 0, tot = totals[k] || 0;
          val.replaceChildren(node("span", "nv", part), node("span", "tot", ` / ${tot}`));
          kp.classList.add("part");
          kp.style.setProperty("--frac", String(tot ? part / tot : 0));
          if (bar) bar.style.width = "";
        } else {
          val.innerHTML = originalKpis.get(kp).html;
          kp.classList.remove("part");
          kp.style.setProperty("--frac", "0");
        }
      });
      if (ovCapEl) {
        if (!sel) {
          ovCapEl.innerHTML = ovCapDefaultHtml;
        } else {
          const nums = list(sel.numbers);
          const unlocated = nums.filter(n => ["unmarked", "unlocated", "none"].includes(issues.get(n)?.location?.kind));
          ovCapEl.replaceChildren(node("b", "", sel.title), document.createTextNode(" · " + (
            nums.length ? `${nums.length}\u00a0个问题` : "无未通过问题"
          )));
          if (unlocated.length) {
            ovCapEl.append(node("br"), document.createTextNode(unlocated.length === nums.length
              ? "暂无可信位置可高亮" : `其中 ${unlocated.length}\u00a0个未标出位置`));
          }
        }
      }
      if (sel && sel.kind === "check") {
        const entry = cells.find(c => c.scope.key === sel.key);
        renderTipCard(entry, Boolean(ovPin && ovPin.key === sel.key));
      } else {
        renderTipCard(null, false);
      }
      if (changedKey || flyCamera) {
        emit();
        updateHighlights();
        updateStatic();
        if (flyCamera && canvasHost === overviewModel) {
          if (ovPin && list(ovPin.numbers).some(n => issueModel(n) >= 0)) focusSelection(true, ovPin.numbers);
          else if (!ovPin) { occludedSelection = false; syncXrayHintUI(); standard("iso", true); }
        }
      }
    }

    const sumCounts = rows => Object.fromEntries([...stateKeys, "total"].map(k => [k, rows.reduce((s, r) => s + (r.counts?.[k] || 0), 0)]));
    const normGroupState = st => st === "indeterminate" ? "incomplete" : st;

    function stopGroupingMotion() {
      groupAnimations.forEach(a => a.cancel());
      groupAnimations = [];
      overviewWrap?.classList.remove("switching");
    }

    reduced.addEventListener("change", () => {
      if (reduced.matches) {
        // Snap any moving checks to their destinations without cancelling label fades.
        for (const a of groupAnimations) if (a.effect.target.matches(".ovc")) a.finish();
      }
    }, events);

    function placeStatusGroups() {
      // Measure in the unchanged category grid, before writing any transforms.
      // Large counts, long category names and the page links can change its width.
      const rect = overviewWrap.getBoundingClientRect(), unit = rect.width / 700 || 1;
      const grid = overviewWrap.querySelector(".ovchecks")?.getBoundingClientRect();
      const start = grid ? (grid.left - rect.left) / unit : 196;
      const gap = Number(overviewWrap.style.getPropertyValue("--ov-gap")) || 8;
      const step = (Number(overviewWrap.style.getPropertyValue("--ov-width")) || 28) + gap;
      const columns = grid ? Math.max(1, Math.floor((grid.width / unit + gap) / step)) : 13;
      const positions = new Map(cells.map(entry => [entry, entry.node.getBoundingClientRect()]));
      const groups = [["fail", "有未通过"], ["incomplete", "有未完成"], ["pass", "已通过"], ["not_applicable", "本次不适用"], ["unsupported", "平台暂不支持"]];
      const seen = new Set(); let row = 0;
      const layer = overviewWrap.querySelector(".ovl");
      for (const [state, label] of groups) {
        const matches = cells.filter(c => c.scope.groupState === state);
        if (!matches.length) continue;
        const uniqueMatches = [];
        matches.forEach(entry => {
          if (entry.scope.selectionKey !== undefined && seen.has(entry.scope.selectionKey)) { entry.node.classList.add("rv-duplicate"); return; }
          if (entry.scope.selectionKey !== undefined) seen.add(entry.scope.selectionKey);
          uniqueMatches.push(entry);
        });
        if (!uniqueMatches.length) continue;
        const heading = node("div", "rv-status-heading");
        heading.dataset.statusKey = state; heading.tabIndex = 0; heading.setAttribute("role", "button");
        heading.style.top = `calc(${24 + row * 40}*var(--u))`;
        heading.append(node("span", "nm", label), document.createTextNode(" "), node("span", "num f11 i3", `${uniqueMatches.length}\u00a0项`));
        const groupChecks = uniqueMatches.map(e => e.scope);
        const allNums = [...new Set(groupChecks.flatMap(s => s.numbers))].sort((a, b) => a - b);
        heading._reportScope = { source: "overview", kind: "status", key: "status:" + state, statusKey: state, title: label, numbers: allNums, counts: sumCounts(groupChecks) };
        layer.append(heading); statusHeadings.push(heading);
        uniqueMatches.forEach((entry, col) => {
          const box = positions.get(entry);
          const x = start + (col % columns) * step;
          const y = 24 + (row + Math.floor(col / columns)) * 40;
          const dx = grid ? x - (box.left - rect.left) / unit : x;
          const dy = grid ? y - (box.top - rect.top) / unit : y;
          entry.node.style.transform = `translate(calc(${dx}*var(--u)),calc(${dy}*var(--u)))`;
        });
        row += Math.ceil(uniqueMatches.length / columns);
      }
    }

    function switchGrouping(on, animate = true) {
      if (!overviewWrap) return;
      const motion = animate && !printing && overviewWrap.offsetWidth > 0;
      const labels = () => [...overviewWrap.querySelectorAll(".ovd,.rv-status-heading")];
      // Status headings are rebuilt from the selected checks; key their opacity by state.
      const key = el => el.dataset.statusKey || el;
      // Sample before cancelling so reversing at any point starts at the painted position.
      const from = motion && !reduced.matches && cells.map(({node}) => getComputedStyle(node).transform);
      const opacity = motion && new Map(labels().map(el => {
        const style = getComputedStyle(el);
        return [key(el), style.visibility === "hidden" ? 0 : Number(style.opacity)];
      }));
      stopGroupingMotion();
      cancelAnimationFrame(hoverFrame); hoverFrame = 0;
      clearTimeout(leaveTimer);
      // A detached 3D frame may still show the previous group's highlights.
      // Restore the live static overlays without losing the user's saved camera.
      if (snapshots.delete(overviewModel)) {
        overviewModel.querySelector(".rv-snapshot")?.remove();
        overviewModel.classList.remove("rv-cached");
      }
      groupMode = on;
      overviewWrap.classList.toggle("rv-by-status", on);
      overviewWrap.dataset.view = on ? "st" : "cat";
      ovViewSeg?.querySelectorAll("[data-v]").forEach(s => {
        const active = (s.dataset.v === "st") === on;
        s.classList.toggle("on", active); s.setAttribute("aria-pressed", String(active));
      });
      if (on) {
        statusHeadings.forEach(h => h.remove());
        statusHeadings = [];
        placeStatusGroups();
      } else {
        cells.forEach(({node}) => {
          node.style.transform = originalTransforms.get(node);
          node.classList.remove("rv-duplicate");
        });
      }
      ovHover = null; ovPin = null; lastOverviewKey = "";
      renderOverview(animate);
      if (!motion) return;

      const style = getComputedStyle(overviewWrap);
      const ms = size => {
        const value = style.getPropertyValue("--duration-" + size).trim();
        return parseFloat(value) * (value.endsWith("ms") ? 1 : 1000) || 0;
      };
      const fadeOut = ms("xs"), fadeIn = ms("sm"), move = from ? ms("lg") : 0;
      // Fade labels at the two ends of the move. Without motion the fades run back to back.
      const duration = Math.max(move, fadeOut + fadeIn);
      if (!duration) return;
      overviewWrap.classList.add("switching");
      if (move) {
        const to = cells.map(({node}) => getComputedStyle(node).transform);
        cells.forEach(({node}, i) => {
          if (from[i] === to[i]) return;
          groupAnimations.push(node.animate([{transform: from[i]}, {transform: to[i]}],
            {duration: move, easing: "ease-in-out"}));
        });
      }
      for (const el of labels()) {
        const show = el.classList.contains("rv-status-heading") === on;
        groupAnimations.push(el.animate([
          {opacity: opacity.get(key(el)) || 0}, {opacity: 0, offset: fadeOut / duration},
          {opacity: 0, offset: (duration - fadeIn) / duration}, {opacity: show ? 1 : 0}
        ], {duration, fill: "both"}));
      }
      const last = groupAnimations.at(-1);
      if (last) last.onfinish = () => { if (groupAnimations.at(-1) === last) stopGroupingMotion(); };
      else stopGroupingMotion();
    }

    function resetGrouping() {
      if (groupMode) switchGrouping(false, false);
      stopGroupingMotion();
      statusHeadings.forEach(n => n.remove());
      statusHeadings = [];
    }

    function bindOverview() {
      overviewWrap = host.querySelector(".ovwrap");
      if (!overviewWrap) return;
      overviewStage = overviewWrap.closest(".stage") || overviewWrap.parentElement;
      overviewModel = host.querySelector("#ovModel");
      ovCapEl = overviewModel?.querySelector(".mcap") || null;
      ovCapDefaultHtml = ovCapEl ? ovCapEl.innerHTML : "";
      wireLegendContainer(overviewModel?.querySelector(".lg"), domAbort.signal);

      cells = []; categoryLabels = [...overviewWrap.querySelectorAll(".ovlab")];
      catStrips.clear();
      kpis = [...host.querySelectorAll("#ovKpi .kp")];
      const layer = overviewWrap.querySelector(".ovl");
      let currentCategory, ordinal = 0, labelIndex = 0;
      for (const element of layer.querySelectorAll(".ovlab,.ovc")) {
        if (element.classList.contains("ovlab")) {
          currentCategory = cats.get(Number(element.dataset.categoryNumber)) || list(D.categories)[labelIndex++];
          element.dataset.categoryNumber = String(currentCategory.number);
          ordinal = 0;
          const strip = node("div", "ovstrip vc");
          element.closest(".ovrow")?.prepend(strip);
          catStrips.set(currentCategory.number, strip);
        }
        if (element.classList.contains("ovc") && currentCategory) {
          const allChecks = list(currentCategory.matrix_checks || currentCategory.checks);
          const rows = allChecks.filter(c => !["absent", "no_structure"].includes(c.state || c.status));
          const c = element.dataset.checkIndex !== undefined && Number.isInteger(Number(element.dataset.checkIndex))
            ? allChecks[Number(element.dataset.checkIndex)] : rows[ordinal++];
          if (!c) continue;
          const st = c.state || c.status || "incomplete";
          const isRef = Boolean(c.reference_category_number);
          const scope = {
            source: "overview", kind: "check",
            key: `check:${currentCategory.number}:${element.dataset.checkIndex ?? ordinal}:${c.selection_key ?? c.display_name}`,
            selectionKey: c.selection_key, categoryNumber: currentCategory.number,
            categoryNumbers: list(c.category_numbers).length ? c.category_numbers : [currentCategory.number],
            refCategoryNumber: c.reference_category_number || null,
            title: c.display_name, state: st, displayState: isRef ? "ref" : st, groupState: normGroupState(st),
            counts: c.counts || {}, numbers: list(c.issue_numbers), gapNumbers: list(c.gap_group_numbers)
          };
          originalTransforms.set(element, element.style.transform);
          cells.push({ node: element, scope });
          element.tabIndex = 0; element.setAttribute("role", "button"); element.setAttribute("aria-label", c.display_name);
          element._reportScope = scope;
        }
      }
      categoryLabels.forEach(n => {
        const c = cats.get(Number(n.dataset.categoryNumber)); if (!c) return;
        n._reportScope = {
          source: "overview", kind: "category", key: "category:" + c.number, categoryNumber: c.number,
          title: c.name, numbers: list(c.issue_numbers), counts: sumCounts(list(c.matrix_checks || c.checks))
        };
        n.tabIndex = 0; n.setAttribute("role", "button");
      });

      overviewStage.querySelector("#ovTip")?.remove();
      tipCard = node("div", "tipc rv-screen"); tipCard.id = "ovTip"; tipCard.setAttribute("role", "region"); tipCard.setAttribute("aria-label", "检查详情");
      overviewStage.append(tipCard);

      ovViewSeg = overviewStage.querySelector("#ovView");
      if (!ovViewSeg) {
        ovViewSeg = node("span", "seg rv-screen"); ovViewSeg.id = "ovView";
        for (const [v, label] of [["cat", "按风险类别"], ["st", "按判定状态"]]) {
          const s = node("span", v === "cat" ? "on" : "", label); s.dataset.v = v; s.setAttribute("role", "button"); s.tabIndex = 0;
          ovViewSeg.append(s);
        }
        (overviewStage.querySelector(".rh") || overviewStage).append(ovViewSeg);
      }
      const activateViewOption = el => {
        const v = el?.dataset?.v; if (!v) return;
        if ((v === "st") !== groupMode) switchGrouping(v === "st");
      };
      ovViewSeg.addEventListener("click", e => activateViewOption(e.target.closest("[data-v]")), domEvents());
      ovViewSeg.addEventListener("keydown", e => {
        if (e.key === "Enter" || e.key === " ") { const opt = e.target.closest("[data-v]"); if (opt) { e.preventDefault(); activateViewOption(opt); } }
      }, domEvents());

      const scopeNode = target => target?.closest?.(".ovc,.ovlab,.rv-status-heading");
      const scheduleClearHover = () => {
        cancelAnimationFrame(hoverFrame); hoverFrame = 0;
        clearTimeout(leaveTimer);
        leaveTimer = setTimeout(() => { if (ovHover) { ovHover = null; renderOverview(false); } }, 90);
      };
      const handleHover = e => {
        if (modal || overviewWrap.classList.contains("switching")) return;
        let n = scopeNode(e.target);
        if (!n && e.type === "pointermove") {
          const unit = overviewWrap.getBoundingClientRect().width / 700;
          let bestDist = Infinity;
          for (const row of cells) {
            if (row.node.classList.contains("rv-duplicate")) continue;
            const r = row.node.getBoundingClientRect();
            const dx = Math.max(r.left - e.clientX, 0, e.clientX - r.right);
            const dy = Math.max(r.top - e.clientY, 0, e.clientY - r.bottom);
            const d = dx * dx + dy * dy;
            if (dx <= 8 * unit && dy <= 10 * unit && d < bestDist) { n = row.node; bestDist = d; }
          }
        }
        if (!n || !n._reportScope) { scheduleClearHover(); return; }
        clearTimeout(leaveTimer);
        const scope = n._reportScope;
        if (ovHover?.key === scope.key) return;
        cancelAnimationFrame(hoverFrame);
        hoverFrame = requestAnimationFrame(() => { hoverFrame = 0; ovHover = scope; renderOverview(false); });
      };
      overviewWrap.addEventListener("pointermove", handleHover, domEvents());
      overviewWrap.addEventListener("focusin", handleHover, domEvents());
      overviewWrap.addEventListener("pointerleave", scheduleClearHover, domEvents());
      overviewWrap.addEventListener("focusout", e => {
        if (!overviewWrap.contains(e.relatedTarget) && !tipCard?.contains(e.relatedTarget)) scheduleClearHover();
      }, domEvents());
      overviewWrap.addEventListener("keydown", e => {
        if ((e.key === "Enter" || e.key === " ") && scopeNode(e.target)) { e.preventDefault(); e.target.click(); }
      }, domEvents());
      overviewStage.addEventListener("click", e => {
        if (e.target.closest("#ovView,.tipc,#ovModel,a")) return;
        cancelAnimationFrame(hoverFrame); hoverFrame = 0;
        const n = scopeNode(e.target);
        if (n && n._reportScope) {
          const sc = n._reportScope;
          ovPin = ovPin?.key === sc.key ? null : sc;
          if (!ovPin) ovHover = null;
          renderOverview(true);
        } else if (ovPin || ovHover) {
          ovPin = null; ovHover = null;
          renderOverview(true);
        }
      }, domEvents());
    }

    function bindCover() {
      const coverEl = host.querySelector("#coverModel");
      if (!coverEl) return;
      coverEl.addEventListener("pointerenter", () => { coverEl.classList.add("rv-hint-on"); }, domEvents());
      coverEl.addEventListener("pointerleave", () => { coverEl.classList.remove("rv-hint-on"); }, domEvents());
    }

    function activateVisible() {
      if (modal || printing || destroyed || window.__DFM_HEADLESS_RENDER__) return;
      const available = [...host.querySelectorAll("#coverModel,#ovModel")]
        .map(n => ({ n, r: n.getBoundingClientRect() }))
        .filter(({ r }) => r.bottom > 60 && r.top < innerHeight && r.right > 0 && r.left < innerWidth);
      available.sort((a, b) => Math.min(b.r.bottom, innerHeight) - Math.max(b.r.top, 60) - (Math.min(a.r.bottom, innerHeight) - Math.max(a.r.top, 60)));
      const target = available[0]?.n;
      if (!target) { detach(true); return; }
      if (target === canvasHost) return;
      const index = Number(target.querySelector("img[data-evidence]")?.dataset.evidence), mi = modelForImage(index);
      attach(target, mi < 0 ? 0 : mi, index, false);
    }

    function bindImages() {
      host.querySelectorAll("img[data-evidence]").forEach(im => {
        if (im.closest('[data-page-kind="issue-map"]')) return;
        const index = Number(im.dataset.evidence), ev = D.evidence?.[index], box = im.parentElement;
        if (!models.length || modelForImage(index) < 0 || box.id === "coverModel" || box.id === "ovModel") return;
        const openThis = trigger => open({ evidenceIndex: index, issueNumber: list(ev?.issue_numbers)[0], opener: trigger });
        const b = makeBtn("三维查看", e => { e.stopPropagation(); openThis(b); }, "rv-image-open rv-screen", domAbort.signal);
        box.append(b);
        if (box.closest(".issue-card,.appendix-grid")) {
          box.classList.add("rv-card-3d-trigger");
          box.addEventListener("click", e => { if (e.target.closest("button,a")) return; openThis(b); }, domEvents());
        }
      });
      host.querySelectorAll(".marker-layer").forEach(svg => {
        if (svg.closest('[data-page-kind="issue-map"]')) return;
        const im = svg.parentElement?.querySelector("img[data-evidence]"), ev = D.evidence?.[Number(im?.dataset.evidence)];
        const groups = [...svg.querySelectorAll(":scope > g.mkg")];
        if (groups.length) {
          groups.forEach(g => {
            const num = g.dataset.p;
            if (!num) return;
            g.dataset.publicIssue = num;
            g.querySelectorAll("*").forEach(n => { n.dataset.publicIssue = num; n.style.pointerEvents = "auto"; });
          });
        } else {
          list(ev?.markers).forEach((marker, i) => [...svg.children].slice(i * 4, i * 4 + 4).forEach(n => { n.dataset.publicIssue = marker.number; n.style.pointerEvents = "auto"; }));
        }
      });
      host.querySelectorAll("[data-check-block]").forEach(block => {
        const [c, i] = block.dataset.checkBlock.split(":").map(Number), check = cats.get(c)?.checks?.[i], points = [];
        const collect = chart => {
          if (!chart) return;
          if (chart.kind === "range") list(chart.points).filter(p => p.state === "pass" && Number.isFinite(p.value)).forEach(p => points.push({ ...p, unit: chart.axis?.unit || "" }));
          else list(chart.rows || chart.tiers).forEach(row => collect(row.chart));
        };
        collect(check?.distribution);
        const dots = [...block.querySelectorAll(".dot.p")];
        if (dots.length === points.length) {
          dots.forEach((dot, idx) => {
            if (dot.dataset.passTip) return;
            const p = points[idx], v = Number(p.value.toFixed(p.unit === "°" ? 1 : 2));
            const valText = p.text ?? (p.value !== 0 && v === 0 ? p.value.toExponential(2) : String(v)) + (p.unit ? " " + p.unit : "");
            dot.dataset.passTip = `${p.part_name || ""}　${valText}　通过`.trim();
          });
        }
      });
      if (!dtip) { dtip = node("div", "rv-dtip rv-screen"); dtip.dataset.reportTransient = "dtip"; document.body.append(dtip); }
      const showPassTip = dot => {
        if (!dtip) return;
        const text = dot?.dataset?.passTip || dot?.dataset?.distributionTip;
        if (!text) { dtip.classList.remove("on"); return; }
        const r = dot.getBoundingClientRect();
        dtip.textContent = text;
        dtip.style.left = Math.round(r.left + r.width / 2) + "px";
        dtip.style.top = Math.round(r.top - 8) + "px";
        dtip.classList.add("on");
      };
      host.addEventListener("pointerover", e => {
        if (modal || e.target.closest(".ovwrap") || e.target.closest('[data-page-kind="overview"],[data-page-kind="issue-map"]')) return;
        if (e.target.closest('.distribution-busy')) { showPassTip(null); return; }
        const passDot = e.target.closest(".dot.p");
        showPassTip(passDot || e.target.closest('[data-distribution-tip]'));
        if (passDot) return;
        const issue = e.target.closest("[data-public-issue],.dot.f[data-p],a[data-ref-kind=issue]"), block = e.target.closest("[data-check-block]");
        if (issue) {
          const ns = [...new Set(String(issue.dataset.publicIssue || issue.dataset.p || issue.dataset.refIndex || '').split(/\s+/).map(Number))].filter(n => issues.has(n)).sort((a,b) => a-b), n = ns[0];
          const key = "issue:" + ns.join(',');
          if (ns.length && catHover?.key !== key) {
            catHover = { source: "category", key, issueNumber: n, numbers: ns, categoryNumber: issues.get(n).primary_category_number };
            updateStatic(); emit();
          }
        } else if (block) {
          const [c, i] = block.dataset.checkBlock.split(":").map(Number), check = cats.get(c)?.checks?.[i];
          if (check && catHover?.key !== "block:" + block.dataset.checkBlock) {
            catHover = { source: "category", key: "block:" + block.dataset.checkBlock, categoryNumber: c, numbers: list(check.issue_numbers) };
            updateStatic();
          }
        }
      }, domEvents());
      host.addEventListener("pointerout", e => {
        if (e.target.closest(".dot.p,[data-distribution-tip]") && !e.relatedTarget?.closest?.(".dot.p,[data-distribution-tip]")) showPassTip(null);
        if (modal || e.target.closest('[data-page-kind="overview"],[data-page-kind="issue-map"]')) return;
        if (catHover && !e.relatedTarget?.closest?.("[data-check-block],.marker-layer")) {
          catHover = null; updateStatic();
        }
      }, domEvents());
      host.addEventListener("click", e => {
        const marker = e.target.closest("[data-public-issue],.dot.f[data-p]");
        if (!marker || marker.closest('[data-page-kind="overview"],[data-page-kind="issue-map"]')) return;
        const n = String(marker.dataset.publicIssue || marker.dataset.p || '').split(/\s+/).map(Number).filter(n => issues.has(n)).sort((a,b) => a-b)[0];
        if (Number.isInteger(n)) scrollToIssueCard(n);
      }, domEvents());
    }

    function refresh() {
      resetGrouping();
      // A refresh may reuse the same DOM; do not capture a hover caption as default.
      if (ovCapEl && host.contains(ovCapEl)) ovCapEl.innerHTML = ovCapDefaultHtml;
      host.querySelectorAll(".rv-group-unlabeled").forEach(n => n.classList.remove("rv-group-unlabeled"));
      domAbort.abort(); domAbort = new AbortController();
      clearTimeout(leaveTimer); cancelAnimationFrame(hoverFrame); hoverFrame = 0;
      detach(false);
      host.querySelectorAll("#ovTip,.rv-image-open,.rv-xray-wrap,.ovstrip,.rv-hover-image").forEach(n => n.remove());
      snapshots.forEach(n => { n.querySelector(".rv-snapshot")?.remove(); n.classList.remove("rv-cached"); });
      snapshots.clear();
      ovHover = null; ovPin = null; catHover = null; groupMode = false; lastOverviewKey = "";
      observer?.disconnect();
      bindCover();
      bindOverview();
      bindImages();
      renderOverview(false);
      observer = new IntersectionObserver(activateVisible, { threshold: [0, 0.25, 0.5, 0.75, 1] });
      host.querySelectorAll("#coverModel,#ovModel").forEach(n => observer.observe(n));
      activateVisible();
    }

    function clearTransient() {
      cancelAnimationFrame(hoverFrame); hoverFrame = 0;
      clearTimeout(leaveTimer);
      close();
      ovHover = null; ovPin = null; catHover = null; occludedSelection = false;
      if (dtip) dtip.classList.remove("on");
      resetGrouping();
      renderOverview(false);
      for (const n of snapshots) { n.querySelector(".rv-snapshot")?.remove(); n.classList.remove("rv-cached"); savedCameras.delete(n); }
      snapshots.clear();
      if (canvasHost) standard("iso", false);
    }

    function preparePrint() {
      window.DFMReportDistribution?.resetAll();
      printing = true; cancelAnimationFrame(staticFrame); staticFrame = 0;
      clearTransient(); detach(false); host.classList.add("rv-printing");
    }
    function restoreReading() {
      printing = false; host.classList.remove("rv-printing"); activateVisible();
    }
    function setTheme(dark) {
      isDarkTheme = Boolean(dark);
      applyThemeLighting();
      updateHighlights();
      updateStatic();
    }
    function destroy() {
      resetGrouping();
      destroyed = true; close(); detach(false);
      cancelAnimationFrame(renderFrame); cancelAnimationFrame(hoverFrame); cancelAnimationFrame(staticFrame);
      clearTimeout(leaveTimer); clearTimeout(idleTimer);
      observer?.disconnect(); abort.abort(); domAbort.abort();
      menuController?.dispose(); menuController = null;
      controls?.dispose(); controls = null;
      disposeSceneObjects();
      renderer?.dispose(); renderer?.forceContextLoss();
      host.querySelectorAll(".rv-screen,.rv-snapshot,.rv-static-selection,.rv-hover-image,.ovstrip").forEach(n => n.remove());
      host.querySelectorAll(".rv-group-unlabeled").forEach(n => n.classList.remove("rv-group-unlabeled"));
      dtip?.remove(); dtip = null;
      snapshots.forEach(n => n.classList.remove("rv-cached"));
    }

    document.addEventListener("scroll", () => {
      if (activeSelection() && !printing && !staticFrame) staticFrame = requestAnimationFrame(() => { staticFrame = 0; updateStatic(); });
    }, { capture: true, passive: true, signal: abort.signal });
    window.addEventListener("resize", () => { resize(); activateVisible(); }, events);
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) { cancelAnimationFrame(renderFrame); renderFrame = 0; }
      else requestRender();
    }, events);
    window.addEventListener("beforeprint", preparePrint, events);
    window.addEventListener("afterprint", restoreReading, events);

    const api = {
      refresh, open, close, clearTransient, preparePrint, restoreReading, destroy, setTheme,
      fit: () => focusSelection(true),
      fitWhole: () => fitWholeModel(true),
      alignView: () => alignNearestView(true),
      standard: name => standard(name, false),
      setXray: on => { xrayEnabled = Boolean(on); if (canvasHost) xrayPrefs.set(canvasHost, xrayEnabled); applyXrayMode(); },
      toggleKind: kind => toggleHighlightKind(kind),
      clearSelection,
      setCameraPose: (dir, up) => {
        if (!renderer || !modelBounds) return;
        const center = modelBounds.getCenter(new THREE.Vector3());
        const aspect = Math.max(1, (camera.right - camera.left) / Math.max(camera.top - camera.bottom, 1e-9));
        const d = new THREE.Vector3(...dir).normalize();
        const u = new THREE.Vector3(...(up || [0, 0, 1])).normalize();
        const h = orthographicVisibleHeight(modelBounds, { direction: d, up: u }, aspect, 1.14);
        applyPose(poseFromState(d, u, center, h));
        requestRender();
      },
      get selection() {
        const sel = activeSelection();
        return { issueNumber: sel?.issueNumber ?? sel?.numbers?.[0] ?? null, categoryNumber: sel?.categoryNumber ?? null };
      },
      state: () => ({
        activeWebGL: renderer && canvasHost ? 1 : 0, allocatedWebGL: renderer ? 1 : 0, modelIndex,
        modal: Boolean(modal), printing, unavailable, renderPending: Boolean(renderFrame),
        cameraMoving: Boolean(cameraMotion), selection: api.selection, groupMode,
        xrayEnabled, occludedSelection, hiddenKinds: [...hiddenKinds], largeRanges: [...largeRangeSet],
        cameraDir: camera ? orthographicCameraOrientation(camera).direction.toArray() : null,
        cameraUp: camera ? orthographicCameraOrientation(camera).up.toArray() : null,
        cameraZoom: camera ? camera.zoom : null,
        compassTransform: compassCubeEl ? compassCubeEl.style.transform : null
      })
    };
    installation = api; refresh(); return api;
  }
  window.ReportViewer = { install };
})();
