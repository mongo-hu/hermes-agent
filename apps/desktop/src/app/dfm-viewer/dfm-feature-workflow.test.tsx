import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ArrowHelper, LineSegments, Mesh, Raycaster, Vector3 } from 'three'
import type * as ThreeTypes from 'three'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { ReviewContext } from './dfm-review'
import { DfmViewerPane } from './dfm-viewer-pane'
import { DfmWorkbench } from './dfm-workbench'

const rendered = vi.hoisted(() => ({
  scene: null as ThreeTypes.Scene | null,
  camera: null as ThreeTypes.OrthographicCamera | null,
  frame: null as FrameRequestCallback | null
}))

vi.mock('three', async importOriginal => {
  const actual = await importOriginal<typeof ThreeTypes>()

  return {
    ...actual,
    WebGLRenderer: class {
      domElement = document.createElement('canvas')
      setPixelRatio() {}
      setSize() {}
      render(scene: ThreeTypes.Scene, camera: ThreeTypes.OrthographicCamera) {
        rendered.scene = scene
        rendered.camera = camera
      }
      dispose() {}
    }
  }
})
vi.mock('three/addons/controls/TrackballControls.js', async () => {
  const { Vector3 } = await import('three')

  return {
    TrackballControls: class {
      target = new Vector3()
      handleResize() {}
      update() {}
      dispose() {}
      addEventListener() {}
      removeEventListener() {}
    }
  }
})

vi.mock('./dfm-viewer-loader.worker?worker&inline', async () => {
  const { prepareScene } = await import('./dfm-prepare-scene')
  return { default: class {
    scene!: Parameters<typeof prepareScene>[0]
    onmessage!: (event: { data: { value: unknown } }) => void
    postMessage({ kind, bytes }: { kind: string; bytes: ArrayBuffer }) {
      const value = JSON.parse(new TextDecoder().decode(bytes))
      if (kind === 'scene') {this.scene = value}
      this.onmessage({ data: { value: kind === 'topology' ? prepareScene(this.scene, value) : value } })
    }
    terminate() {}
  } }
})

const previousBridge = window.hermesDesktop
const previousScroll = Element.prototype.scrollIntoView
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  Object.defineProperty(window, 'hermesDesktop', { configurable: true, value: previousBridge })
  Object.defineProperty(Element.prototype, 'scrollIntoView', { configurable: true, value: previousScroll })
  rendered.scene = null
  rendered.camera = null
  rendered.frame = null
})

function faceMaterials(): number[] {
  let materials: number[] = []
  rendered.scene?.traverse(object => {
    if (object instanceof Mesh && Array.isArray(object.material) && object.material.length === 4) {
      materials = object.geometry.groups.map((group: { materialIndex?: number }) => group.materialIndex ?? 0)
    }
  })

  return materials
}

function expand(label: string) {
  const details = screen.getByText(label).closest('details')!
  details.open = true
  fireEvent(details, new Event('toggle'))

  return details
}

async function mountObjectMenuWorkflow(inWorkbench = false, embedded = false, streamed = false) {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  vi.stubGlobal('requestAnimationFrame', (frame: FrameRequestCallback) => { rendered.frame = frame; return 0 })
  vi.stubGlobal('cancelAnimationFrame', () => {})
  vi.stubGlobal('PointerEvent', MouseEvent)
  Object.defineProperty(Element.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() })
  const project = 'dfm_0123456789ab'

  const refs = [1, 2, 3, 4, 5].map(index => ({ kind: 'face' as const, index, entity_id: `face-${index}`,
    input_sha256: 'a'.repeat(64), topology_snapshot_id: 'topology-A' }))

  let state: ReviewContext = { project_id: project, revision: 7, snapshot_id: 'discovery-A',
    annotations: [{ annotation_id: 'APPEARANCE', kind: 'appearance', value: 'appearance',
      status: 'active', geometry_refs: [refs[0]] }], forming_scopes: [],
    features: [
      { feature_id: 'BOSS_1', kind: 'hollow_boss', confidence: 1, properties: { geometry_refs: refs.slice(0, 2) } },
      { feature_id: 'BLEND_1', kind: 'blend', confidence: 1, properties: { geometry_refs: refs.slice(1, 3) } }
    ], review_groups: [
      { review_group_id: 'boss', kind: 'ordinary_structure', target_refs: ['BOSS_1'], status: 'pending_review' },
      { review_group_id: 'blend', kind: 'ordinary_structure', target_refs: ['BLEND_1'], status: 'pending_review' },
      { review_group_id: 'appearance', kind: 'surface_attribute', target_refs: ['APPEARANCE'], status: 'pending_review' }
    ] }

  const manifest = { contract_version: 'hermes.dfm.viewer/v2', project_id: project, status: 'discovery',
    project_revision: state.revision, snapshot_id: state.snapshot_id, review_groups: state.review_groups,
    features: state.features.map(feature => ({ ...feature, geometry_refs: feature.properties.geometry_refs,
      subtype: '', method: 'native', parameters: feature.properties, diagnostics: {} })),
    issues: [], issue_count: 0, scene_path: 'scene.json', topology_path: 'topology.json' }

  const scene = { schema_version: 2, render_mesh_snapshot: { triangle_count: 10 }, primitives: [{ primitive_id: 'body',
    vertices: refs.flatMap((_, i) => [[i * 2, 0, 0], [i * 2 + 1, 0, 0], [i * 2 + 1, 1, 0], [i * 2, 1, 0]]),
    triangles: refs.flatMap((_, i) => [[i * 4, i * 4 + 1, i * 4 + 2], [i * 4, i * 4 + 2, i * 4 + 3]]) }] }

  const topology = { schema_version: 2, faces: refs.map((geometry_ref, i) => ({ geometry_ref,
    triangle_refs: [i * 2, i * 2 + 1].map(triangle_id => ({ primitive_id: 'body', triangle_id })) })) }

  const api = vi.fn(async (_request: { path: string; method?: string; body?: unknown }) => structuredClone(state))
  const readJsonFile = vi.fn(async (path: string) => path.endsWith('scene.json') ? scene : path.endsWith('topology.json') ? topology : manifest)
  const readJsonChunk = vi.fn(async (path: string, offset: number | null) => {
    const value = path.endsWith('final.json') ? { ...manifest, scope_id: 'analysis-final', status: 'completed' } : await readJsonFile(path)
    const bytes = new TextEncoder().encode(JSON.stringify(value))
    return { revision: path, size: bytes.byteLength, bytes: offset === null ? new ArrayBuffer(0) : bytes.buffer }
  })
  const openDfmViewerWindow = vi.fn(async () => ({ ok: true }))
  Object.defineProperty(window, 'hermesDesktop', { configurable: true, value: {
    api, readJsonFile, openDfmViewerWindow, readJsonChunk: streamed ? readJsonChunk : undefined
  } })
  const target = { projectId: project, manifestPath: '/project/viewer.json', status: 'discovery' as const }
  const view = render(inWorkbench
    ? <DfmWorkbench analysisView={<div>Analysis conversation</div>} target={target} />
    : <DfmViewerPane embedded={embedded} target={target} />)
  await screen.findByText('带孔 BOSS 柱 · 1 组待确认', {}, { timeout: 5000 })
  const canvas = document.querySelector('canvas')!
  canvas.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, width: 400, height: 400, right: 400, bottom: 400, toJSON() {} })
  const ray = vi.spyOn(Raycaster.prototype, 'intersectObject')

  const clickCanvas = (triangle: number | null, button = 0, drag = false) => {
    ray.mockImplementation(object => object.type === 'Mesh' && triangle !== null ? ([{ faceIndex: triangle }] as never) : [])
    fireEvent.pointerDown(canvas, { button, buttons: button === 2 ? 2 : 1, clientX: 180, clientY: 180 })

    if (drag) {
      fireEvent.pointerMove(window, { button, buttons: 2, clientX: 240, clientY: 180 })
    } else {
      fireEvent.pointerUp(canvas, { button, clientX: 180, clientY: 180 })
    }
  }

  return { api, canvas, clickCanvas, readJsonFile, readJsonChunk, view, target, openDfmViewerWindow,
    getState: () => state, setState: (next: ReviewContext) => { state = next } }
}

async function mountFormingWorkflow(inWorkbench = false) {
  const workflow = await mountObjectMenuWorkflow(inWorkbench)
  const refs = [1, 2, 3, 4, 5].map(index => ({ kind: 'face' as const, index, entity_id: `face-${index}`,
    input_sha256: 'a'.repeat(64), topology_snapshot_id: 'topology-A' }))
  workflow.setState({ ...workflow.getState(),
    forming_scopes: [
      { forming_scope_id: 'COMPLETE', kind: 'undercut', mode: 'local', status: 'candidate',
        geometry_refs: refs.slice(0, 2), undercut_geometry_refs: refs.slice(0, 1),
        draw_direction: [1, 0, 0], direction_source: 'inferred', mechanism_kind: 'slider',
        coordinate_system: 'model', candidate_solutions: [] },
      { forming_scope_id: 'UNKNOWN', kind: 'undercut', mode: 'local', status: 'candidate',
        geometry_refs: refs.slice(3), undercut_geometry_refs: refs.slice(3, 4),
        draw_direction: null, direction_source: null, mechanism_kind: 'undetermined',
        coordinate_system: 'model', candidate_solutions: [] }
    ],
    review_groups: [
      ...workflow.getState().review_groups,
      { review_group_id: 'complete', kind: 'forming_scope', target_refs: ['COMPLETE'], status: 'pending_review' },
      { review_group_id: 'unknown', kind: 'forming_scope', target_refs: ['UNKNOWN'], status: 'pending_review' }
    ]
  })
  workflow.api.mockImplementation(async request => {
    if (request.path.endsWith('/direction')) {
      const body = request.body as Record<string, unknown>
      const confirmed = body.action === 'confirm'
      const state = workflow.getState()
      workflow.setState({ ...state, revision: state.revision + 1, snapshot_id: 'discovery-edited',
        forming_scopes: state.forming_scopes.map(scope => scope.forming_scope_id === body.forming_scope_id ? {
          ...scope, geometry_refs: body.geometry_refs as typeof refs,
          undercut_geometry_refs: body.undercut_geometry_refs as typeof refs,
          draw_direction: body.draw_direction as number[] | null,
          mechanism_kind: body.mechanism_kind as typeof scope.mechanism_kind,
          direction_source: body.draw_direction ? 'user_confirmed' : null,
          status: confirmed ? 'confirmed' : 'candidate'
        } : scope),
        review_groups: state.review_groups.map(group => group.target_refs.includes(String(body.forming_scope_id)) ? {
          ...group, status: confirmed ? 'confirmed' : 'pending_review'
        } : group)
      })
      return { ...structuredClone(workflow.getState()), direction_status: confirmed ? 'forming_scopes_confirmed' : 'forming_direction_staged' }
    }
    return structuredClone(workflow.getState())
  })
  fireEvent.click(screen.getByRole('button', { name: '刷新' }))
  await screen.findByText('局部成型方案 · 2 组待确认')
  const category = screen.getByText('出模设置', { exact: false, selector: 'summary' }).closest('details')!
  category.open = true
  fireEvent(category, new Event('toggle'))
  expand('局部成型方案 · 2 组待确认')
  await screen.findByRole('button', { name: /^COMPLETE/ })
  return { ...workflow, refs }
}

function formingOutlineBounds() {
  const outline = rendered.scene?.getObjectByName('forming-scope-outline')
  expect(outline).toBeInstanceOf(LineSegments)
  const geometry = (outline as LineSegments).geometry
  geometry.computeBoundingBox()
  return [geometry.boundingBox!.min.x, geometry.boundingBox!.max.x]
}

function directionArrowVisible() {
  let visible = false
  rendered.scene?.traverse(object => {
    if (object instanceof ArrowHelper && object.parent?.visible) {visible = true}
  })
  return visible
}

describe('candidate confirmation and feature editing', () => {
  it('keeps the selected face, camera and buffers when only the result manifest changes', async () => {
    const { canvas, clickCanvas, readJsonChunk, view, target } = await mountObjectMenuWorkflow(false, false, true)
    clickCanvas(4)
    expect(screen.getByText('当前面 #3')).toBeTruthy()
    const camera = rendered.camera
    const selected = faceMaterials()
    readJsonChunk.mockClear()
    view.rerender(<DfmViewerPane target={{ ...target, manifestPath: '/project/final.json', status: 'completed' }} />)
    await screen.findByText(/analysis-final/)
    expect(document.querySelector('canvas')).toBe(canvas)
    expect(rendered.camera).toBe(camera)
    expect(screen.getByText('当前面 #3')).toBeTruthy()
    expect(faceMaterials()).toEqual(selected)
    expect(readJsonChunk.mock.calls.filter(([, offset]) => offset !== null)).toEqual([['/project/final.json', 0]])
  })

  it('sleeps between changes and redraws once when a hidden model is revealed', async () => {
    let notify: (entries: { isIntersecting: boolean }[]) => void = () => {}
    vi.stubGlobal('IntersectionObserver', class {
      constructor(callback: typeof notify) { notify = callback }
      observe() {}
      disconnect() {}
    })
    const { canvas, clickCanvas } = await mountObjectMenuWorkflow()
    const host = canvas.parentElement!
    const drawPending = () => {
      const pending = rendered.frame
      expect(pending).toBeTypeOf('function')
      rendered.frame = null
      pending!(performance.now())
    }
    drawPending()
    expect(rendered.frame).toBeNull()
    const camera = rendered.camera
    clickCanvas(2)
    drawPending()
    expect(rendered.frame).toBeNull()
    notify([{ isIntersecting: false }])
    host.hidden = true
    clickCanvas(null)
    expect(rendered.frame).toBeNull()
    host.hidden = false
    notify([{ isIntersecting: true }])
    drawPending()
    expect(rendered.camera).toBe(camera)
    expect(rendered.frame).toBeNull()
  })

  it.each([
    { surface: 'workbench', inWorkbench: true, embedded: false, canPopout: true },
    { surface: 'legacy embedded viewer', inWorkbench: false, embedded: true, canPopout: true },
    { surface: 'standalone viewer', inWorkbench: false, embedded: false, canPopout: false }
  ])('preserves layout and opens the current model from $surface', async ({ inWorkbench, embedded, canPopout }) => {
    const { api, openDfmViewerWindow } = await mountObjectMenuWorkflow(inWorkbench, embedded)
    const layout = document.querySelector<HTMLElement>('section[style]')!
    expect(Boolean(layout.style.gridTemplateColumns)).toBe(!embedded)
    expect(Boolean(layout.style.gridTemplateRows)).toBe(embedded)
    const popout = screen.queryByRole('button', { name: '弹出' })
    expect(Boolean(popout)).toBe(canPopout)
    api.mockClear()
    if (popout) {
      fireEvent.click(popout)
      await waitFor(() => expect(openDfmViewerWindow).toHaveBeenCalledExactlyOnceWith('/project/viewer.json'))
    } else {
      expect(openDfmViewerWindow).not.toHaveBeenCalled()
    }
    expect(api).not.toHaveBeenCalled()
    expect(screen.getByLabelText('DFM 三维画布')).toBeTruthy()
  })

  it.each([
    { confidence: 0.726, quality: undefined, label: '72.6%' },
    { confidence: 0, quality: undefined, label: '0%' },
    { confidence: 0, quality: { confidence_available: false }, label: '未提供' }
  ])('preserves confidence $label when a pending card becomes confirmed', async ({ confidence, quality, label }) => {
    const workflow = await mountObjectMenuWorkflow()
    const state = workflow.getState()
    workflow.setState({ ...state, revision: state.revision + 1,
      features: state.features.map(feature => feature.feature_id === 'BOSS_1'
        ? { ...feature, confidence, properties: { ...feature.properties, quality } } : feature) })
    workflow.api.mockImplementation(async request => {
      if (request.path.endsWith('/confirm')) {
        const current = workflow.getState()
        const ids = (request.body as { review_group_ids: string[] }).review_group_ids
        workflow.setState({ ...current, revision: current.revision + 1,
          review_groups: current.review_groups.map(group => ids.includes(group.review_group_id)
            ? { ...group, status: 'confirmed' } : group) })
      }
      return structuredClone(workflow.getState())
    })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '刷新' })) })
    expand('带孔 BOSS 柱 · 1 组待确认')
    const pending = document.querySelector('[data-review-object="BOSS_1"]') as HTMLElement
    expect(within(pending).getByTitle(/^识别置信度仅供/).textContent).toContain(label)
    expect(within(pending).getByRole('button', { name: '带孔 BOSS 柱 #1' })).toBeTruthy()
    fireEvent.click(within(pending).getByRole('button', { name: '确认' }))
    await screen.findByText('已确认特征 · 1 个实例')
    fireEvent.click(screen.getByText('带孔 BOSS 柱 · 1 个实例'))
    const confirmed = document.querySelector('[data-review-object="BOSS_1"]') as HTMLElement
    expect(within(confirmed).getByTitle(/^识别置信度仅供/).textContent).toContain(label)
    expect(within(confirmed).getByRole('button', { name: '带孔 BOSS 柱 #1' })).toBeTruthy()
    expect(within(confirmed).queryByRole('button', { name: '确认' })).toBeNull()
    expect(workflow.getState().features[0].confidence).toBe(confidence)
    fireEvent.click(within(confirmed).getByRole('button', { name: '定位' }))
    expect(within(confirmed).getByRole('button', { name: '带孔 BOSS 柱 #1' }).getAttribute('aria-pressed')).toBe('true')
  })

  it.each([false, true])('shows preparation and elapsed time at the current plan while pending (workbench=%s)', async inWorkbench => {
    const { api, getState } = await mountFormingWorkflow(inWorkbench)
    let finish!: (context: ReviewContext) => void
    const pending = new Promise<ReviewContext>(resolve => { finish = resolve })
    api.mockImplementation(async request => request.path.endsWith('/prepare') ? pending : structuredClone(getState()))
    const row = document.querySelector('[data-review-object="UNKNOWN"]') as HTMLElement
    fireEvent.click(within(row).getByRole('button', { name: /^UNKNOWN/ }))
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
    fireEvent.click(within(row).getByRole('button', { name: '补充缺失信息' }))

    const waiting = within(row).getByRole('button', { name: '正在准备编辑…（0 秒）' }) as HTMLButtonElement
    expect(waiting.disabled).toBe(true)
    expect(within(row).getByRole('status').textContent).toContain('若几何会话已释放，需要先恢复')
    expect(screen.queryByRole('region', { name: '编辑局部成型方案' })).toBeNull()
    fireEvent.click(waiting)
    expect(api.mock.calls.filter(([request]) => request.path.endsWith('/prepare'))).toHaveLength(1)
    act(() => { vi.advanceTimersByTime(3000) })
    expect(within(row).getByRole('button', { name: '正在准备编辑…（3 秒）' })).toBe(waiting)

    await act(async () => { finish(structuredClone(getState())); await pending })
    expect(within(row).queryByRole('status')).toBeNull()
    expect(within(row).getByRole('region', { name: '编辑局部成型方案' })).toBeTruthy()
    expect(api.mock.calls.filter(([request]) => request.path.endsWith('/direction'))).toHaveLength(0)
    if (inWorkbench) {
      expect(screen.getByRole('region', { name: '分析过程' }).textContent).toContain('Analysis conversation')
      expect(screen.getByRole('region', { name: '三维模型与问题' }).contains(row)).toBe(true)
      expect(screen.getByRole('button', { name: '弹出' })).toBeTruthy()
    }
  })

  it.each([false, true])('shows a failed prepare and allows retry without changing review state (workbench=%s)', async inWorkbench => {
    const { api, getState } = await mountFormingWorkflow(inWorkbench)
    const original = structuredClone(getState())
    let fail!: (error: Error) => void
    const pending = new Promise<ReviewContext>((_resolve, reject) => { fail = reject })
    api.mockImplementation(async request => request.path.endsWith('/prepare') ? pending : structuredClone(getState()))
    const row = document.querySelector('[data-review-object="UNKNOWN"]') as HTMLElement
    fireEvent.click(within(row).getByRole('button', { name: /^UNKNOWN/ }))
    fireEvent.click(within(row).getByRole('button', { name: '补充缺失信息' }))
    await act(async () => { fail(new Error('几何会话恢复失败，请重试。')); await pending.catch(() => undefined) })

    expect(within(row).getByRole('alert').textContent).toContain('准备编辑失败：几何会话恢复失败，请重试。')
    expect(within(row).queryByRole('status')).toBeNull()
    const retry = within(row).getByRole('button', { name: '补充缺失信息' }) as HTMLButtonElement
    expect(retry.disabled).toBe(false)
    expect(getState()).toEqual(original)
    expect(screen.queryByRole('region', { name: '编辑局部成型方案' })).toBeNull()

    api.mockImplementation(async () => structuredClone(getState()))
    fireEvent.click(retry)
    await screen.findByRole('region', { name: '编辑局部成型方案' })
    expect(within(row).queryByRole('alert')).toBeNull()
    expect(api.mock.calls.filter(([request]) => request.path.endsWith('/prepare'))).toHaveLength(2)
    expect(getState()).toEqual(original)
    if (inWorkbench) {
      expect(screen.getByRole('region', { name: '分析过程' }).textContent).toContain('Analysis conversation')
    }
  })

  it.each([false, true])('shows both face roles and confirms local proposal edits in one request (workbench=%s)', async inWorkbench => {
    const { api, clickCanvas, refs, getState } = await mountFormingWorkflow(inWorkbench)
    const row = document.querySelector('[data-review-object="COMPLETE"]') as HTMLElement
    fireEvent.click(within(row).getByRole('button', { name: /^COMPLETE/ }))
    const model = screen.getByLabelText('DFM 三维画布')
    expect(model.getAttribute('data-undercut-faces')).toBe('[1]')
    expect(model.getAttribute('data-forming-faces')).toBe('[1,2]')
    expect(model.getAttribute('data-direction-vector')).toBe('[1,0,0]')
    // The shared face retains its amber surface and the cyan forming boundary.
    expect(faceMaterials()).toEqual([2, 0, 0, 0, 0])
    expect(formingOutlineBounds()).toEqual([0, 3])
    fireEvent.click(within(row).getByRole('button', { name: '修改' }))
    const editor = await screen.findByRole('region', { name: '编辑局部成型方案' })
    fireEvent.click(within(editor).getByRole('button', { name: '调整倒扣面' }))
    clickCanvas(0)
    clickCanvas(4)
    fireEvent.click(within(editor).getByRole('button', { name: '结束选面' }))
    fireEvent.click(within(editor).getByRole('button', { name: '调整成型面' }))
    clickCanvas(0)
    clickCanvas(6)
    fireEvent.click(within(editor).getByRole('button', { name: '结束选面' }))
    fireEvent.change(within(editor).getByRole('combobox', { name: '成型机构' }), { target: { value: 'lifter' } })
    fireEvent.change(within(editor).getByRole('textbox', { name: '方向向量' }), { target: { value: '[0,2,0]' } })
    expect(model.getAttribute('data-undercut-faces')).toBe('[3]')
    expect(model.getAttribute('data-forming-faces')).toBe('[2,4]')
    expect(faceMaterials()).toEqual([0, 0, 2, 0, 0])
    expect(formingOutlineBounds()).toEqual([2, 7])
    expect(api.mock.calls.filter(([request]) => request.path.endsWith('/direction') || request.method === 'PATCH')).toHaveLength(0)
    fireEvent.click(within(editor).getByRole('button', { name: '确认方案' }))
    await waitFor(() => expect(getState().forming_scopes[0].status).toBe('confirmed'))
    const writes = api.mock.calls.filter(([request]) => request.method === 'PATCH' ||
      (request.method === 'POST' && !request.path.endsWith('/prepare')))
    expect(writes).toHaveLength(1)
    expect(writes[0][0]).toMatchObject({ method: 'POST', path: '/api/dfm/projects/dfm_0123456789ab/discovery/review/direction',
      body: { action: 'confirm', forming_scope_id: 'COMPLETE', geometry_refs: [refs[1], refs[3]],
        undercut_geometry_refs: [refs[2]], mechanism_kind: 'lifter', draw_direction: [0, 1, 0],
        expected_revision: 7, expected_snapshot_id: 'discovery-A' } })
    await waitFor(() => expect(screen.queryByRole('region', { name: '编辑局部成型方案' })).toBeNull())
    if (inWorkbench) {
      expect(screen.getByRole('region', { name: '分析过程' }).textContent).toContain('Analysis conversation')
    }
  })

  it('clears the previous arrow for unknown candidates, cancels edits, and stages missing fields without confirmation', async () => {
    const { api, clickCanvas, refs, getState } = await mountFormingWorkflow()
    fireEvent.click(screen.getByRole('button', { name: /^COMPLETE/ }))
    const model = screen.getByLabelText('DFM 三维画布')
    expect(model.getAttribute('data-direction-vector')).toBe('[1,0,0]')
    expect(directionArrowVisible()).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: /^UNKNOWN/ }))
    expect(model.getAttribute('data-direction-vector')).toBeNull()
    expect(directionArrowVisible()).toBe(false)
    expect(model.getAttribute('data-direction-scope')).toBe('UNKNOWN')
    expect(model.getAttribute('data-undercut-faces')).toBe('[4]')
    expect(formingOutlineBounds()).toEqual([6, 9])
    fireEvent.click(screen.getByRole('button', { name: '补充缺失信息' }))
    let editor = await screen.findByRole('region', { name: '编辑局部成型方案' })
    fireEvent.click(within(editor).getByRole('button', { name: '调整成型面' }))
    clickCanvas(6)
    clickCanvas(8)
    fireEvent.click(within(editor).getByRole('button', { name: '结束选面' }))
    fireEvent.change(within(editor).getByRole('combobox', { name: '成型机构' }), { target: { value: 'lifter' } })
    expect((within(editor).getByRole('button', { name: '确认方案' }) as HTMLButtonElement).disabled).toBe(true)
    expect(model.getAttribute('data-forming-faces')).toBe('[]')
    expect(rendered.scene?.getObjectByName('forming-scope-outline')).toBeUndefined()
    fireEvent.click(within(editor).getByRole('button', { name: '取消修改' }))
    expect(model.getAttribute('data-forming-faces')).toBe('[4,5]')
    expect(getState().forming_scopes[1].mechanism_kind).toBe('undetermined')
    expect(api.mock.calls.filter(([request]) => request.path.endsWith('/direction') || request.method === 'PATCH')).toHaveLength(0)

    fireEvent.click(screen.getByRole('button', { name: '补充缺失信息' }))
    editor = await screen.findByRole('region', { name: '编辑局部成型方案' })
    fireEvent.click(within(editor).getByRole('button', { name: '调整成型面' }))
    clickCanvas(6)
    clickCanvas(8)
    fireEvent.click(within(editor).getByRole('button', { name: '结束选面' }))
    fireEvent.change(within(editor).getByRole('combobox', { name: '成型机构' }), { target: { value: 'lifter' } })
    fireEvent.click(within(editor).getByRole('button', { name: '暂存，稍后处理' }))
    await waitFor(() => expect(screen.queryByRole('region', { name: '编辑局部成型方案' })).toBeNull())
    const writes = api.mock.calls.filter(([request]) => request.path.endsWith('/direction') || request.method === 'PATCH')
    expect(writes).toHaveLength(1)
    expect(writes[0][0].body).toEqual({ action: 'stage', forming_scope_id: 'UNKNOWN', geometry_refs: [],
      undercut_geometry_refs: [refs[3]], mechanism_kind: 'lifter', draw_direction: null,
      expected_revision: 7, expected_snapshot_id: 'discovery-A' })
    expect(getState().review_groups.find(group => group.review_group_id === 'unknown')?.status).toBe('pending_review')
  })

  it('selects faces beneath a visible direction arrow while editing either face role', async () => {
    const { canvas } = await mountFormingWorkflow()
    fireEvent.click(screen.getByRole('button', { name: /^COMPLETE/ }))
    fireEvent.click(screen.getByRole('button', { name: '修改' }))
    const editor = await screen.findByRole('region', { name: '编辑局部成型方案' })
    vi.mocked(Raycaster.prototype.intersectObject).mockImplementation(object =>
      object instanceof ArrowHelper || object.type === 'Mesh' ? ([{ faceIndex: 4 }] as never) : [])
    const model = screen.getByLabelText('DFM 三维画布')
    for (const role of ['倒扣面', '成型面']) {
      fireEvent.click(within(editor).getByRole('button', { name: `调整${role}` }))
      expect(directionArrowVisible()).toBe(true)
      fireEvent.pointerDown(canvas, { button: 0, clientX: 180, clientY: 180 })
      fireEvent.pointerUp(canvas, { button: 0, clientX: 180, clientY: 180 })
      fireEvent.click(within(editor).getByRole('button', { name: '结束选面' }))
    }
    expect(model.getAttribute('data-undercut-faces')).toBe('[1,3]')
    expect(model.getAttribute('data-forming-faces')).toBe('[1,2,3]')
  })

  it('preserves both face drafts and direction when another window changes the same local proposal', async () => {
    const { api, clickCanvas, refs, getState, setState } = await mountFormingWorkflow()
    fireEvent.click(screen.getByRole('button', { name: /^COMPLETE/ }))
    fireEvent.click(screen.getByRole('button', { name: '修改' }))
    const editor = await screen.findByRole('region', { name: '编辑局部成型方案' })
    fireEvent.click(within(editor).getByRole('button', { name: '调整倒扣面' }))
    clickCanvas(4)
    fireEvent.click(within(editor).getByRole('button', { name: '结束选面' }))
    fireEvent.click(within(editor).getByRole('button', { name: '调整成型面' }))
    clickCanvas(6)
    fireEvent.click(within(editor).getByRole('button', { name: '结束选面' }))
    fireEvent.change(within(editor).getByRole('textbox', { name: '方向向量' }), { target: { value: '[0,1,0]' } })
    setState({ ...getState(), revision: 8, snapshot_id: 'discovery-other-window',
      forming_scopes: getState().forming_scopes.map(scope => scope.forming_scope_id === 'COMPLETE'
        ? { ...scope, geometry_refs: [refs[4]] } : scope) })
    fireEvent.click(within(editor).getByRole('button', { name: '确认方案' }))
    await screen.findByRole('button', { name: '重新载入最新区域' })
    expect((within(editor).getByRole('textbox', { name: '方向向量' }) as HTMLInputElement).value).toBe('[0,1,0]')
    const model = screen.getByLabelText('DFM 三维画布')
    expect(model.getAttribute('data-undercut-faces')).toBe('[1,3]')
    expect(model.getAttribute('data-forming-faces')).toBe('[1,2,4]')
    expect((within(editor).getByRole('button', { name: '确认方案' }) as HTMLButtonElement).disabled).toBe(true)
    expect((within(editor).getByRole('button', { name: '暂存，稍后处理' }) as HTMLButtonElement).disabled).toBe(true)
    expect(api.mock.calls.filter(([request]) => request.path.endsWith('/direction') || request.method === 'PATCH')).toHaveLength(0)
  })

  it('requires an overlap choice, prefers an explicitly selected owner, and never treats raw model hits as background', async () => {
    const { api, clickCanvas } = await mountObjectMenuWorkflow()
    clickCanvas(2, 2)
    let menu = screen.getByRole('menu', { name: '审核对象菜单' })
    expect(within(menu).getByText('该面属于多个审核对象')).toBeTruthy()
    expect(within(menu).queryByRole('menuitem', { name: /删除识别项/ })).toBeNull()
    fireEvent.click(within(menu).getByRole('menuitem', { name: /BLEND_1/ }))
    expect(faceMaterials()).toEqual([0, 2, 2, 0, 0])
    expect(within(menu).getByText(/BLEND_1/)).toBeTruthy()
    clickCanvas(0, 2)
    menu = screen.getByRole('menu', { name: '审核对象菜单' })
    expect(within(menu).getByText('该面属于多个审核对象')).toBeTruthy()
    fireEvent.keyDown(window, { key: 'Escape' })
    clickCanvas(0)
    clickCanvas(2, 2)
    menu = screen.getByRole('menu', { name: '审核对象菜单' })
    expect(within(menu).queryByText('该面属于多个审核对象')).toBeNull()
    expect(within(menu).getByText(/BOSS_1/)).toBeTruthy()
    expect(faceMaterials()).toEqual([2, 2, 0, 0, 0])

    // Face 5 exists in the mesh but belongs to no review object. A raw hit without
    // any topology mapping likewise must not start the background view gesture.
    clickCanvas(8, 2)
    expect(screen.queryByRole('menu', { name: '审核对象菜单' })).toBeNull()
    clickCanvas(999, 2, true)
    expect(screen.queryByRole('group', { name: '视图方向菜单' })).toBeNull()
    fireEvent.pointerCancel(window)
    clickCanvas(null, 2, true)
    expect(screen.getByRole('group', { name: '视图方向菜单' })).toBeTruthy()
    fireEvent.pointerCancel(window)
    expect(api.mock.calls.filter(([request]) => request.method === 'POST')).toHaveLength(0)
  })

  it.each(['up', 'align'] as const)('fits and centers the whole model when the %s menu command follows local focus and rotation', async command => {
    const { api, clickCanvas } = await mountObjectMenuWorkflow()
    let now = performance.now()
    vi.spyOn(performance, 'now').mockImplementation(() => now)
    const finishAnimation = async () => {
      now += 300
      await act(() => { rendered.frame!(now) })
      rendered.camera!.updateMatrixWorld()
    }
    const camera = rendered.camera!
    const model = rendered.scene!.getObjectByProperty('type', 'Mesh') as Mesh
    model.geometry.computeBoundingBox()
    const bounds = model.geometry.boundingBox!.clone().applyMatrix4(model.matrixWorld)
    const center = bounds.getCenter(new Vector3())
    const corners = [bounds.min.x, bounds.max.x].flatMap(x =>
      [bounds.min.y, bounds.max.y].flatMap(y =>
        [bounds.min.z, bounds.max.z].map(z => new Vector3(x, y, z))))

    fireEvent.click(screen.getByText('带孔 BOSS 柱 · 1 组待确认'))
    const row = document.querySelector('[data-review-object="BOSS_1"]') as HTMLElement
    fireEvent.click(within(row).getByRole('button', { name: '定位' }))
    await finishAnimation()
    const host = screen.getByLabelText('DFM 三维画布')
    const localTarget = new Vector3().fromArray(JSON.parse(host.dataset.cameraTarget!))
    expect(localTarget.distanceTo(center)).toBeGreaterThan(1)
    expect(corners.some(corner => Math.abs(corner.clone().project(camera).x) > 1)).toBe(true)

    // The existing Trackball mock does not consume gestures. Set the camera to
    // the equivalent rotated pose while retaining the actual local focus/zoom.
    camera.position.copy(localTarget).add(new Vector3(1, 0.1, 0.08).normalize().multiplyScalar(30))
    camera.up.set(0.1, 0.3, 1).normalize()
    camera.lookAt(localTarget)
    camera.updateMatrixWorld()
    clickCanvas(null, 2, true)
    const menu = screen.getByRole('group', { name: '视图方向菜单' })
    if (command === 'up') {
      fireEvent.click(within(menu).getByRole('button', { name: '上视' }))
    } else {
      fireEvent.pointerMove(window, { button: 2, buttons: 2, clientX: 240, clientY: 120 })
      fireEvent.pointerUp(window, { button: 2, clientX: 240, clientY: 120 })
    }
    await finishAnimation()

    expect(screen.queryByRole('group', { name: '视图方向菜单' })).toBeNull()
    const target = new Vector3().fromArray(JSON.parse(host.dataset.cameraTarget!))
    expect(target.distanceTo(center)).toBeLessThan(1e-7)
    const projectedCenter = center.clone().project(camera)
    expect(projectedCenter.x).toBeCloseTo(0)
    expect(projectedCenter.y).toBeCloseTo(0)
    for (const corner of corners) {
      const projected = corner.clone().project(camera)
      expect(Math.abs(projected.x)).toBeLessThan(1)
      expect(Math.abs(projected.y)).toBeLessThan(1)
      expect(Math.abs(projected.z)).toBeLessThan(1)
    }
    const expectedForward = command === 'up' ? new Vector3(0, 0, -1) : new Vector3(-1, 0, 0)
    const expectedUp = command === 'up' ? new Vector3(0, 1, 0) : new Vector3(0, 0, 1)
    expect(camera.getWorldDirection(new Vector3()).distanceTo(expectedForward)).toBeLessThan(1e-7)
    expect(camera.up.distanceTo(expectedUp)).toBeLessThan(1e-7)
    expect(api.mock.calls.filter(([request]) => request.method === 'POST' || request.method === 'PATCH')).toHaveLength(0)
  })

  it('protects the active face draft and review checkboxes from object context menus', async () => {
    const { api, canvas, clickCanvas } = await mountObjectMenuWorkflow()
    fireEvent.click(screen.getByText('带孔 BOSS 柱 · 1 组待确认'))
    const row = document.querySelector('[data-review-object="BOSS_1"]') as HTMLElement
    fireEvent.click(within(row).getByRole('checkbox', { name: '选择 BOSS_1' }))
    fireEvent.click(within(row).getByRole('button', { name: '编辑选面' }))
    const editor = await screen.findByRole('region', { name: '编辑特征选面' })
    clickCanvas(8)
    expect(within(editor).getByText('已选 3 个面 · 新增 1 · 移除 0')).toBeTruthy()
    const materials = faceMaterials()
    clickCanvas(2, 2)
    expect(screen.queryByRole('menu', { name: '审核对象菜单' })).toBeNull()
    expect(screen.getByRole('region', { name: '编辑特征选面' })).toBe(editor)
    expect(within(editor).getByText('已选 3 个面 · 新增 1 · 移除 0')).toBeTruthy()
    expect(faceMaterials()).toEqual(materials)
    expect(document.querySelector('canvas')).toBe(canvas)
    fireEvent.click(within(editor).getByRole('button', { name: '取消编辑' }))
    expect((screen.getByRole('checkbox', { name: '选择 BOSS_1' }) as HTMLInputElement).checked).toBe(true)
    expect(api.mock.calls.filter(([request]) => request.method === 'POST' || request.method === 'PATCH')).toHaveLength(0)
  })

  it('closes stale object menus and deletes once against the refreshed review identity', async () => {
    const { api, clickCanvas, getState, setState } = await mountObjectMenuWorkflow()
    clickCanvas(0)
    clickCanvas(2, 2)
    expect(screen.getByRole('menu', { name: '审核对象菜单' })).toBeTruthy()
    setState({ ...getState(), revision: 9, snapshot_id: 'discovery-B' })
    fireEvent.click(screen.getByRole('button', { name: '刷新' }))
    await waitFor(() => expect(screen.queryByRole('menu', { name: '审核对象菜单' })).toBeNull())
    clickCanvas(2, 2)
    const menu = screen.getByRole('menu', { name: '审核对象菜单' })
    let complete!: (value: ReviewContext) => void
    api.mockImplementationOnce(() => new Promise(resolve => { complete = resolve }))
    fireEvent.click(within(menu).getByRole('menuitem', { name: /删除识别项/ }))
    expect(screen.queryByRole('menu', { name: '审核对象菜单' })).toBeNull()
    clickCanvas(4, 2)
    expect(screen.queryByRole('menu', { name: '审核对象菜单' })).toBeNull()
    const pending = screen.getAllByRole('button', { name: '提交中…' })
    expect(pending.every(button => (button as HTMLButtonElement).disabled)).toBe(true)
    fireEvent.click(pending[0])
    const writes = api.mock.calls.filter(([request]) => request.method === 'POST')
    expect(writes).toHaveLength(1)
    expect(writes[0][0]).toMatchObject({ path: '/api/dfm/projects/dfm_0123456789ab/discovery/review/remove',
      body: { review_group_id: 'boss', expected_revision: 9, expected_snapshot_id: 'discovery-B' } })

    const next = { ...getState(), revision: 10, snapshot_id: 'discovery-C',
      features: getState().features.filter(feature => feature.feature_id !== 'BOSS_1'),
      review_groups: getState().review_groups.filter(group => group.review_group_id !== 'boss') }

    setState(next)
    await act(async () => { complete(structuredClone(next)) })
    expect(document.querySelector('[data-review-object="BOSS_1"]')).toBeNull()
    expect(faceMaterials()).toEqual([0, 0, 0, 0, 0])
    expect(screen.getByRole('status').textContent).toContain('已删除识别项')
  })

  it('selects a whole category, toggles a single identity across faces, and only clears on a short left background click', async () => {
    vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
    vi.stubGlobal('requestAnimationFrame', () => 0)
    vi.stubGlobal('cancelAnimationFrame', () => {})
    vi.stubGlobal('PointerEvent', MouseEvent)
    Object.defineProperty(Element.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() })
    const refs = [1, 2, 3, 4].map(index => ({ kind: 'face', index }))

    const features = [
      { feature_id: 'boss-1', kind: 'hollow_boss', geometry_refs: refs.slice(0, 2) },
      { feature_id: 'boss-2', kind: 'hollow_boss', geometry_refs: [refs[2]] },
      { feature_id: 'blend-1', kind: 'blend', geometry_refs: [refs[3]] }
    ].map(feature => ({ ...feature, subtype: '', method: 'native', parameters: {}, diagnostics: {} }))

    const manifest = { contract_version: 'hermes.dfm.viewer/v2', status: 'completed', features,
      issues: [], issue_count: 0, scene_path: 'scene.json', topology_path: 'topology.json' }

    const scene = { schema_version: 2, render_mesh_snapshot: { triangle_count: 8 }, primitives: [{
      primitive_id: 'body',
      vertices: refs.flatMap((_, i) => [[i * 2, 0, 0], [i * 2 + 1, 0, 0], [i * 2 + 1, 1, 0], [i * 2, 1, 0]]),
      triangles: refs.flatMap((_, i) => [[i * 4, i * 4 + 1, i * 4 + 2], [i * 4, i * 4 + 2, i * 4 + 3]])
    }] }

    const topology = { schema_version: 2, faces: refs.map((geometry_ref, i) => ({ geometry_ref,
      triangle_refs: [i * 2, i * 2 + 1].map(triangle_id => ({ primitive_id: 'body', triangle_id })) })) }

    Object.defineProperty(window, 'hermesDesktop', { configurable: true, value: {
      readJsonFile: vi.fn(async (path: string) => path.endsWith('scene.json') ? scene : path.endsWith('topology.json') ? topology : manifest)
    } })
    render(<DfmViewerPane target={{ manifestPath: '/example/viewer.json', status: 'completed' }} />)
    await screen.findByText('已确认特征 · 3 个实例')
    fireEvent.click(screen.getByRole('tab', { name: /特征点/ }))
    const canvas = document.querySelector('canvas')!
    canvas.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, width: 400, height: 400, right: 400, bottom: 400, toJSON() {} })
    const ray = vi.spyOn(Raycaster.prototype, 'intersectObject')

    const clickCanvas = (triangle: number | null, button = 0, distance = 0) => {
      ray.mockImplementation(object => object.type === 'Mesh' && triangle !== null ? ([{ faceIndex: triangle }] as never) : [])
      fireEvent.pointerDown(canvas, { button, clientX: 100, clientY: 100 })
      fireEvent.pointerUp(canvas, { button, clientX: 100 + distance, clientY: 100 })
    }

    const bossTitle = screen.getByText('带孔 BOSS 柱 · 2 个实例')
    const blendTitle = screen.getByText('圆角链 · 1 个实例')
    fireEvent.click(bossTitle)
    expect(faceMaterials()).toEqual([2, 2, 2, 0])
    expect(bossTitle.closest('details')?.open).toBe(true)
    clickCanvas(0)
    expect(faceMaterials()).toEqual([2, 2, 0, 0])
    clickCanvas(2)
    expect(faceMaterials()).toEqual([0, 0, 0, 0])
    expect(bossTitle.closest('details')?.open).toBe(false)
    fireEvent.click(bossTitle)
    fireEvent.click(bossTitle)
    expect(faceMaterials()).toEqual([0, 0, 0, 0])
    expect(bossTitle.closest('details')?.open).toBe(false)
    fireEvent.click(bossTitle)
    fireEvent.click(blendTitle)
    expect(faceMaterials()).toEqual([0, 0, 0, 2])
    expect(bossTitle.closest('details')?.open).toBe(false)
    const blendRow = document.querySelector('[data-review-object="blend-1"]') as HTMLElement
    fireEvent.click(within(blendRow).getByRole('button', { name: '圆角链 #3' }))
    fireEvent.click(within(blendRow).getByRole('button', { name: '圆角链 #3' }))
    expect(faceMaterials()).toEqual([0, 0, 0, 0])
    expect(blendTitle.closest('details')?.open).toBe(false)
    clickCanvas(0)
    clickCanvas(null, 1)
    clickCanvas(null, 2)
    clickCanvas(null, 0, 5)
    expect(faceMaterials()).toEqual([2, 2, 0, 0])
    clickCanvas(null, 0, 4)
    expect(faceMaterials()).toEqual([0, 0, 0, 0])
    expect(bossTitle.closest('details')?.open).toBe(false)
    expect(screen.getByRole('tab', { name: /特征点/ })).toBeTruthy()
  })

  it.each(['fallback', 'server'] as const)('presents each thin-steel region once and locates unioned source faces (%s)', async projection => {
    vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
    vi.stubGlobal('requestAnimationFrame', () => 0)
    vi.stubGlobal('cancelAnimationFrame', () => {})
    Object.defineProperty(Element.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() })
    const refs = [1, 2, 3, 4].map(index => ({ kind: 'face', index }))
    const issues = [
      ['wall-1', 'C_WALL_SPACING', 'region-a', 0],
      ['wall-2', 'C_WALL_SPACING', 'region-a', 1],
      ['boss-1', 'C_HOLLOW_BOSS_SPACING', 'region-a', 1],
      ['boss-2', 'C_HOLLOW_BOSS_SPACING', 'region-a', 0],
      ['rib-1', 'C_RIB_SPACING', 'region-b', 2],
      ['wall-3', 'C_WALL_SPACING', 'region-b', 3]
    ].map(([evaluation_id, check_id, physical_region_id, face]) => ({
      evaluation_id, check_id, physical_region_id, source_snapshot_id: 'snapshot-a',
      geometry_refs: [refs[Number(face)]], triangle_refs: [], message: 'Gap failed',
      localization_status: 'preliminary'
    }))
    const manifest = { contract_version: 'hermes.dfm.viewer/v2', status: 'completed', features: [],
      issues, issue_count: 6, scene_path: 'scene.json', topology_path: 'topology.json',
      ...(projection === 'server' ? { issue_groups: [
        { ...issues[1], geometry_refs: refs.slice(0, 2) }, // Representative differs from the first raw source.
        { ...issues[4], geometry_refs: refs.slice(2, 4) }
      ] } : {}) }
    const scene = { schema_version: 2, render_mesh_snapshot: { triangle_count: 8 }, primitives: [{
      primitive_id: 'body',
      vertices: refs.flatMap((_, i) => [[i * 2, 0, 0], [i * 2 + 1, 0, 0], [i * 2 + 1, 1, 0], [i * 2, 1, 0]]),
      triangles: refs.flatMap((_, i) => [[i * 4, i * 4 + 1, i * 4 + 2], [i * 4, i * 4 + 2, i * 4 + 3]])
    }] }
    const topology = { schema_version: 2, faces: refs.map((geometry_ref, i) => ({ geometry_ref,
      triangle_refs: [i * 2, i * 2 + 1].map(triangle_id => ({ primitive_id: 'body', triangle_id })) })) }
    Object.defineProperty(window, 'hermesDesktop', { configurable: true, value: {
      readJsonFile: vi.fn(async (path: string) => path.endsWith('scene.json') ? scene : path.endsWith('topology.json') ? topology : manifest)
    } })
    render(<DfmViewerPane target={{ manifestPath: '/example/viewer.json', status: 'completed' }} />)
    const first = await screen.findByText('薄钢区域 1 · 2 项关联检查')
    expect(faceMaterials()).toEqual([1, 1, 0, 0])
    expect(screen.getAllByText(/薄钢区域 \d · 2 项关联检查/)).toHaveLength(2)
    expect(screen.getAllByRole('button', { name: '定位此区域' })).toHaveLength(2)
    const group = first.closest('details')!
    group.open = true
    expect(within(group).getAllByRole('button')).toHaveLength(3)
    expect(within(group).getAllByText(/2 条来源/)).toHaveLength(2)
    fireEvent.click(within(group).getByRole('button', { name: '定位此区域' }))
    expect(faceMaterials()).toEqual([1, 1, 0, 0])
    expect(issues).toHaveLength(6)
    expect(issues[0].geometry_refs).toEqual([refs[0]])
  })

  it.each(['removed', 'changed'] as const)('preserves the edit baseline and draft when another window has %s the feature', async change => {
    vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
    vi.stubGlobal('requestAnimationFrame', () => 0)
    vi.stubGlobal('cancelAnimationFrame', () => {})
    vi.stubGlobal('PointerEvent', MouseEvent)
    Object.defineProperty(Element.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() })
    const project = 'dfm_0123456789ab'
    const refs = [1, 2, 3].map(index => ({ kind: 'face' as const, index, input_sha256: 'a'.repeat(64), topology_snapshot_id: 'topology-A' }))

    let state: ReviewContext = { project_id: project, revision: 7, snapshot_id: 'discovery-A', annotations: [], forming_scopes: [],
      features: [
        { feature_id: 'BOSS_1', kind: 'hollow_boss', confidence: 1, properties: { geometry_refs: [refs[0]] } },
        { feature_id: 'BLEND_1', kind: 'blend', confidence: 1, properties: { geometry_refs: [refs[1]] } }
      ], review_groups: [
        { review_group_id: 'boss', kind: 'ordinary_structure', target_refs: ['BOSS_1'], status: 'pending_review' },
        { review_group_id: 'blend', kind: 'ordinary_structure', target_refs: ['BLEND_1'], status: 'pending_review' }
      ] }

    const manifest = { contract_version: 'hermes.dfm.viewer/v2', project_id: project, status: 'discovery',
      project_revision: state.revision, snapshot_id: state.snapshot_id, review_groups: state.review_groups,
      features: state.features.map(feature => ({ ...feature, geometry_refs: feature.properties.geometry_refs,
        subtype: '', method: 'native', parameters: feature.properties, diagnostics: {} })),
      issues: [], issue_count: 0, scene_path: 'scene.json', topology_path: 'topology.json' }

    const scene = { schema_version: 2, render_mesh_snapshot: { triangle_count: 6 }, primitives: [{ primitive_id: 'body',
      vertices: refs.flatMap((_, i) => [[i * 2, 0, 0], [i * 2 + 1, 0, 0], [i * 2 + 1, 1, 0], [i * 2, 1, 0]]),
      triangles: refs.flatMap((_, i) => [[i * 4, i * 4 + 1, i * 4 + 2], [i * 4, i * 4 + 2, i * 4 + 3]]) }] }

    const topology = { schema_version: 2, faces: refs.map((geometry_ref, i) => ({ geometry_ref,
      triangle_refs: [i * 2, i * 2 + 1].map(triangle_id => ({ primitive_id: 'body', triangle_id })) })) }

    const api = vi.fn(async (_request: { path: string; method?: string }) => structuredClone(state))
    const readJsonFile = vi.fn(async (path: string) => path.endsWith('scene.json') ? scene : path.endsWith('topology.json') ? topology : manifest)
    Object.defineProperty(window, 'hermesDesktop', { configurable: true, value: { api, readJsonFile } })
    render(<DfmViewerPane target={{ projectId: project, manifestPath: '/project/viewer.json', status: 'discovery' }} />)
    fireEvent.click(await screen.findByText('带孔 BOSS 柱 · 1 组待确认'))
    const row = document.querySelector('[data-review-object="BOSS_1"]') as HTMLElement
    fireEvent.click(within(row).getByRole('button', { name: '编辑选面' }))
    const editor = await screen.findByRole('region', { name: '编辑特征选面' })
    const canvas = document.querySelector('canvas')!
    canvas.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, width: 400, height: 400, right: 400, bottom: 400, toJSON() {} })
    vi.spyOn(Raycaster.prototype, 'intersectObject').mockImplementation(object => object.type === 'Mesh' ? ([{ faceIndex: 4 }] as never) : [])
    fireEvent.pointerDown(canvas, { button: 0, clientX: 100, clientY: 100 })
    fireEvent.pointerUp(canvas, { button: 0, clientX: 100, clientY: 100 })
    expect(within(editor).getByText('已选 2 个面 · 新增 1 · 移除 0')).toBeTruthy()
    const readsBeforeRefresh = readJsonFile.mock.calls.length

    // Another window changes the persisted target while this window owns an unsaved draft.
    state = { ...state, revision: state.revision + 1, snapshot_id: 'discovery-B',
      features: change === 'removed' ? state.features.filter(feature => feature.feature_id !== 'BOSS_1') : state.features.map(feature =>
        feature.feature_id === 'BOSS_1' ? { ...feature, properties: { geometry_refs: refs.slice(0, 2) } } : feature),
      review_groups: change === 'removed' ? state.review_groups.filter(group => group.review_group_id !== 'boss') : state.review_groups }
    fireEvent.click(screen.getByRole('button', { name: '刷新' }))
    await screen.findByText('当前区域已修改或移除，草稿仍保留。请取消编辑，或重新载入最新区域。')
    expect(screen.getByRole('region', { name: '编辑特征选面' })).toBe(editor)
    expect(within(editor).getByText('编辑带孔 BOSS 柱 · BOSS_1')).toBeTruthy()
    expect(within(editor).getByText('已选 2 个面 · 新增 1 · 移除 0')).toBeTruthy()
    expect(document.querySelector('canvas')).toBe(canvas)
    expect(readJsonFile.mock.calls).toHaveLength(readsBeforeRefresh)
    const save = within(editor).getByRole('button', { name: '保存选面' }) as HTMLButtonElement
    expect(save.disabled).toBe(true)
    fireEvent.click(save)
    expect(api.mock.calls.filter(([request]) => request.method === 'PATCH')).toHaveLength(0)
    fireEvent.click(within(editor).getByRole('button', { name: '恢复原选面' }))
    expect(within(editor).getByText('已选 1 个面 · 新增 0 · 移除 0')).toBeTruthy()

    if (change === 'removed') {
      expect(document.querySelector('[data-review-object="BOSS_1"]')).toBeNull()
      fireEvent.click(within(editor).getByRole('button', { name: '取消编辑' }))
      await waitFor(() => expect(screen.queryByRole('region', { name: '编辑特征选面' })).toBeNull())
      expect(screen.queryByRole('button', { name: '重新载入最新区域' })).toBeNull()
    } else {
      fireEvent.click(screen.getByRole('button', { name: '重新载入最新区域' }))
      await waitFor(() => expect(within(editor).getByText('已选 2 个面 · 新增 0 · 移除 0')).toBeTruthy())
      expect(save.disabled).toBe(false)
      expect(screen.queryByRole('button', { name: '重新载入最新区域' })).toBeNull()
    }
  })

  it.each(['discovery', 'completed'] as const)(
    'moves confirmed results once, preserves a failed edit, and returns a saved revision to pending (%s)',
    async initialStatus => {
      vi.stubGlobal(
        'ResizeObserver',
        class {
          observe() {}
          disconnect() {}
        }
      )
      vi.stubGlobal('requestAnimationFrame', () => 0)
      vi.stubGlobal('cancelAnimationFrame', () => {})
      vi.stubGlobal('PointerEvent', MouseEvent)
      Object.defineProperty(Element.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() })
      const project = 'dfm_0123456789ab'

      const refs = [1, 2, 3, 4, 5].map(index => ({
        kind: 'face' as const,
        index,
        entity_id: `face-${index}`,
        input_sha256: 'a'.repeat(64),
        topology_snapshot_id: 'topology-A'
      }))

      let state: ReviewContext = {
        project_id: project,
        revision: 7,
        snapshot_id: 'discovery-A',
        edit_timeout_ms: 180_000,
        annotations: [
          {
            annotation_id: 'APPEARANCE',
            kind: 'appearance',
            value: 'appearance',
            status: 'active',
            geometry_refs: [refs[0], refs[2]]
          }
        ],
        forming_scopes: [
          {
            forming_scope_id: 'MAIN',
            kind: 'main_forming',
            mode: 'main',
            mechanism_kind: 'none', undercut_geometry_refs: [], candidate_solutions: [], coordinate_system: 'model', direction_source: 'user_confirmed',
            draw_direction: [0, 0, 1],
            geometry_refs: refs
          },
          { forming_scope_id: 'SIDE', kind: 'undercut', mode: 'local', draw_direction: null, geometry_refs: [refs[3]],
            mechanism_kind: 'undetermined', undercut_geometry_refs: [refs[3]], candidate_solutions: [], coordinate_system: 'model', direction_source: null }
        ],
        features: [
          { feature_id: 'BOSS_1', kind: 'hollow_boss', confidence: 1, properties: { geometry_refs: [refs[0]] } },
          { feature_id: 'BLEND_1', kind: 'blend', confidence: 1, properties: { geometry_refs: [refs[1]] } }
        ],
        review_groups: [
          {
            review_group_id: 'attribute',
            kind: 'surface_attribute',
            target_refs: ['APPEARANCE'],
            status: 'pending_review'
          },
          { review_group_id: 'main', kind: 'product_forming', target_refs: ['MAIN'], status: 'confirmed' },
          { review_group_id: 'side', kind: 'forming_scope', target_refs: ['SIDE'], status: 'pending_review' },
          { review_group_id: 'boss', kind: 'ordinary_structure', target_refs: ['BOSS_1'], status: 'pending_review' },
          { review_group_id: 'blend', kind: 'ordinary_structure', target_refs: ['BLEND_1'], status: 'pending_review' }
        ]
      }

      const manifest = {
        contract_version: 'hermes.dfm.viewer/v2',
        status: initialStatus,
        project_id: project,
        snapshot_id: state.snapshot_id,
        project_revision: 7,
        review_status: 'pending',
        review_groups: state.review_groups,
        scope_id: 'injection',
        verification_level: 'experimental',
        scene_path: 'scene.json',
        topology_path: 'topology.json',
        issues:
          initialStatus === 'completed'
            ? [
                {
                  evaluation_id: 'existing-issue',
                  metric_id: 'wall_thickness',
                  title: 'Existing issue',
                  actual: 3,
                  expected: 2,
                  operator: '<=',
                  geometry_refs: refs
                }
              ]
            : [],
        issue_count: initialStatus === 'completed' ? 1 : 0,
        features: state.features.map(feature => ({
          ...feature,
          subtype: '',
          method: 'native',
          geometry_refs: feature.properties.geometry_refs,
          parameters: {},
          diagnostics: {}
        }))
      }

      const scene = {
        schema_version: 2,
        render_mesh_snapshot: { render_mesh_snapshot_id: 'mesh-A', triangle_count: 10 },
        primitives: [
          {
            primitive_id: 'body',
            vertices: refs.flatMap((_, i) => [
              [i * 2, 0, 0],
              [i * 2 + 1, 0, 0],
              [i * 2 + 1, 1, 0],
              [i * 2, 1, 0]
            ]),
            triangles: refs.flatMap((_, i) => [
              [i * 4, i * 4 + 1, i * 4 + 2],
              [i * 4, i * 4 + 2, i * 4 + 3]
            ])
          }
        ]
      }

      const topology = {
        schema_version: 2,
        faces: refs.map((geometry_ref, i) => ({
          geometry_ref,
          triangle_refs: [i * 2, i * 2 + 1].map(triangle_id => ({ primitive_id: 'body', triangle_id }))
        }))
      }

      let failedOnce = false
      let directionFailedOnce = false
      let directionRacedOnce = false
      let delayedRefresh: Promise<ReviewContext> | null = null

      const api = vi.fn(async (request: { path: string; method?: string; body?: Record<string, unknown>; timeoutMs?: number }) => {
        if (!request.method && request.path.endsWith('/review') && delayedRefresh) {
          const response = delayedRefresh
          delayedRefresh = null

          return response
        }

        if (request.path.endsWith('/remove')) {
          state = { ...state, revision: state.revision + 1,
            features: state.features.filter(feature => feature.feature_id !== 'BLEND_1'),
            review_groups: state.review_groups.filter(group => group.review_group_id !== 'blend') }

          return { ...structuredClone(state), viewer_manifest: '/project/discovery-viewer.json' }
        }

        if (request.path.endsWith('/prepare')) {
          expect(request.timeoutMs).toBe(state.edit_timeout_ms)

          return structuredClone(state)
        }

        if (
          request.path.endsWith('/direction') &&
          request.method === 'POST' &&
          request.body?.forming_scope_id === 'SIDE'
        ) {
          expect(request.timeoutMs).toBe(state.edit_timeout_ms)
          state = {
            ...state,
            revision: state.revision + 1,
            snapshot_id: 'discovery-C',
            forming_scopes: state.forming_scopes.map(scope =>
              scope.forming_scope_id === 'SIDE'
                ? { ...scope, draw_direction: [1, 0, 0], status: 'candidate' as const }
                : scope
            )
          }

          return {
            ...structuredClone(state),
            viewer_manifest: '/project/discovery-viewer.json',
            direction_status: 'forming_direction_staged'
          }
        }

        if (request.path.endsWith('/direction') && request.method === 'POST') {
          expect(request.timeoutMs).toBe(state.edit_timeout_ms)

          if (!directionFailedOnce) {
            directionFailedOnce = true
            throw new Error('Direction save failed')
          }

          if (!directionRacedOnce) {
            directionRacedOnce = true
            state = { ...state, revision: state.revision + 1, snapshot_id: 'discovery-raced' }
            throw new Error('409 geometry_edit_conflict: The reviewed snapshot changed')
          }

          state = {
            ...state,
            revision: state.revision + 1,
            snapshot_id: 'discovery-D',
            forming_scopes: state.forming_scopes.map(scope =>
              scope.mode === 'main' ? { ...scope, draw_direction: [1, 0, 0] } : scope
            )
          }

          return { ...structuredClone(state), viewer_manifest: '/project/discovery-viewer.json' }
        }

        if (request.method === 'POST') {
          state = {
            ...state,
            revision: state.revision + 1,
            review_groups: state.review_groups.map(group =>
              group.review_group_id === 'boss' ? { ...group, status: 'confirmed' as const } : group
            )
          }
        } else if (request.method === 'PATCH') {
          expect(request.timeoutMs).toBe(state.edit_timeout_ms)

          if (!failedOnce) {
            failedOnce = true
            throw new Error('保存失败，请重试')
          }

          state = {
            ...state,
            revision: state.revision + 1,
            snapshot_id: 'discovery-B',
            features: state.features.map(feature =>
              feature.feature_id === 'BOSS_1'
                ? { ...feature, properties: { geometry_refs: refs.slice(0, 2) } }
                : feature
            ),
            review_groups: [
              ...state.review_groups.map(group =>
                group.review_group_id === 'boss' ? { ...group, status: 'stale' as const } : group
              ),
              {
                review_group_id: 'boss-revised',
                kind: 'ordinary_structure',
                target_refs: ['BOSS_1'],
                status: 'pending_review'
              }
            ]
          }

          return {
            revision: state.revision,
            discovery_snapshot_id: state.snapshot_id,
            geometry_refs: refs.slice(0, 2),
            viewer_manifest: '/project/discovery-viewer.json'
          }
        }

        return structuredClone(state)
      })

      const readJsonFile = vi.fn(async (path: string) =>
        path.endsWith('scene.json')
          ? scene
          : path.endsWith('topology.json')
            ? topology
            : {
                ...manifest,
                status: path.endsWith('discovery-viewer.json') ? 'discovery' : initialStatus,
                issues: path.endsWith('discovery-viewer.json') ? [] : manifest.issues,
                issue_count: path.endsWith('discovery-viewer.json') ? 0 : manifest.issue_count,
                project_revision: state.revision,
                snapshot_id: state.snapshot_id,
                review_groups: state.review_groups,
                features: state.features.map(feature => ({
                  ...feature,
                  subtype: '',
                  method: 'native',
                  geometry_refs: feature.properties.geometry_refs,
                  parameters: {},
                  diagnostics: {}
                }))
              }
      )

      Object.defineProperty(window, 'hermesDesktop', {
        configurable: true,
        value: {
          api,
          readJsonFile
        }
      })

      const view = render(
        <DfmViewerPane target={{ projectId: project, manifestPath: '/project/viewer.json', status: initialStatus }} />
      )

      await screen.findByText('已确认特征 · 0 个实例')
      let canvas = document.querySelector('canvas')!
      canvas.getBoundingClientRect = () => ({
        x: 0,
        y: 0,
        left: 0,
        top: 0,
        width: 400,
        height: 400,
        right: 400,
        bottom: 400,
        toJSON() {}
      })
      const ray = vi.spyOn(Raycaster.prototype, 'intersectObject')
      const canvasRect = canvas.getBoundingClientRect

      const pick = (triangle: number) => {
        canvas = document.querySelector('canvas')!
        canvas.getBoundingClientRect = canvasRect
        ray.mockImplementation(object => (object.type === 'Mesh' ? ([{ faceIndex: triangle }] as never) : []))
        fireEvent.pointerDown(canvas, { button: 0, clientX: 100, clientY: 100 })
        fireEvent.pointerUp(canvas, { button: 0, clientX: 100, clientY: 100 })
      }

      pick(0)
      await screen.findByRole('checkbox', { name: '选择 BOSS_1' })
      const major = screen.getByText('结构特征', { exact: false, selector: 'summary' }).closest('details')!
      pick(0)
      await waitFor(() => expect(document.querySelector<HTMLDetailsElement>('[data-review-bucket="structure:hollow_boss"]')?.open).toBe(false))
      expect(faceMaterials()).toEqual([0, 0, 0, 0, 0])
      expect(major.open).toBe(true)
      pick(0)
      await screen.findByRole('checkbox', { name: '选择 BOSS_1' })
      fireEvent.click(screen.getByRole('checkbox', { name: '选择 BOSS_1' }))
      ray.mockReturnValue([])
      fireEvent.pointerDown(canvas, { button: 0, clientX: 100, clientY: 100 })
      fireEvent.pointerUp(canvas, { button: 0, clientX: 102, clientY: 100 })
      expect(faceMaterials()).toEqual([0, 0, 0, 0, 0])
      pick(0)
      expect((await screen.findByRole('checkbox', { name: '选择 BOSS_1' }) as HTMLInputElement).checked).toBe(true)
      fireEvent.click(screen.getByRole('checkbox', { name: '选择 BOSS_1' }))
      const staleContext = structuredClone(state)
      let finishStaleRefresh!: (value: ReviewContext) => void
      delayedRefresh = new Promise(resolve => { finishStaleRefresh = resolve })
      fireEvent.click(screen.getByRole('button', { name: '刷新' }))
      pick(2)
      const blendRow = document.querySelector('[data-review-object="BLEND_1"]') as HTMLElement
      const originalCanvas = canvas
      const readsBeforeRemoval = readJsonFile.mock.calls.length
      within(blendRow).getByText('详情').closest('details')!.open = true
      fireEvent.click(within(blendRow).getByRole('button', { name: '删除特征' }))
      await waitFor(() => expect(state.features.some(feature => feature.feature_id === 'BLEND_1')).toBe(false))
      await waitFor(() => expect(screen.queryByText('Existing issue')).toBeNull())
      expect(document.querySelector('canvas')).toBe(originalCanvas)
      expect(readJsonFile.mock.calls).toHaveLength(readsBeforeRemoval)
      expect(faceMaterials()).toEqual([0, 0, 0, 0, 0])
      pick(4)
      await screen.findByRole('checkbox', { name: '选择 APPEARANCE' })
      expect(document.querySelector('[data-review-object="APPEARANCE"]')?.className).toContain('border-amber-400')
      expect(faceMaterials()).toEqual([2, 0, 2, 0, 0])
      await act(async () => { finishStaleRefresh(staleContext) })
      expect(faceMaterials()).toEqual([2, 0, 2, 0, 0])
      expect(document.querySelector('canvas')).toBe(originalCanvas)
      pick(6)
      await screen.findByRole('checkbox', { name: '选择 SIDE' })
      expect(document.querySelector('[data-review-object="SIDE"]')?.className).toContain('border-cyan-300')
      fireEvent.click(
        within(document.querySelector('[data-review-object="SIDE"]') as HTMLElement).getByRole('button', {
          name: '补充缺失信息'
        })
      )
      const stagedEditor = await screen.findByRole('region', { name: '编辑局部成型方案' })
      fireEvent.change(within(stagedEditor).getByRole('textbox', { name: '方向向量' }), {
        target: { value: '[1,0,0]' }
      })
      await act(async () => { fireEvent.click(within(stagedEditor).getByRole('button', { name: '暂存，稍后处理' })) })
      await waitFor(() => expect(screen.queryByRole('region', { name: '编辑局部成型方案' })).toBeNull())
      expect(state.review_groups.find(group => group.review_group_id === 'side')?.status).toBe('pending_review')
      await waitFor(() => expect(document.querySelector('canvas')).not.toBeNull())
      pick(8)
      await screen.findByText('整件主出模设置')
      expect(document.querySelector('[data-review-object="MAIN"]')?.className).toContain('border-amber-400')
      fireEvent.click(
        within(document.querySelector('[data-review-object="MAIN"]') as HTMLElement).getByRole('button', {
          name: '编辑主方向'
        })
      )
      const directionEditor = await screen.findByRole('region', { name: '编辑出模方向' })
      fireEvent.change(within(directionEditor).getByRole('textbox', { name: '方向向量' }), {
        target: { value: '[1,0,0]' }
      })
      expect(document.querySelector('[data-direction-vector]')?.getAttribute('data-direction-vector')).toBe('[1,0,0]')
      state = { ...state, revision: state.revision + 1, snapshot_id: 'unrelated-new-review' }
      const mainPins = { expected_revision: state.revision, expected_snapshot_id: state.snapshot_id }
      fireEvent.click(within(directionEditor).getByRole('button', { name: '保存主方向' }))
      await screen.findByText('Direction save failed')
      expect((within(directionEditor).getByRole('textbox', { name: '方向向量' }) as HTMLInputElement).value).toBe(
        '[1,0,0]'
      )
      state = {
        ...state,
        revision: state.revision + 1,
        snapshot_id: 'changed-target',
        forming_scopes: state.forming_scopes.map(scope =>
          scope.mode === 'main' ? { ...scope, draw_direction: [0, 1, 0] } : scope
        )
      }
      fireEvent.click(within(directionEditor).getByRole('button', { name: '保存主方向' }))
      await screen.findByRole('button', { name: '重新载入最新区域' })
      expect((within(directionEditor).getByRole('textbox', { name: '方向向量' }) as HTMLInputElement).value).toBe(
        '[1,0,0]'
      )
      expect((within(directionEditor).getByRole('button', { name: '保存主方向' }) as HTMLButtonElement).disabled).toBe(
        true
      )
      expect(
        api.mock.calls.filter(
          ([request]) => request.path.endsWith('/direction') && request.body?.forming_scope_id === 'MAIN'
        )
      ).toHaveLength(1)
      fireEvent.click(screen.getByRole('button', { name: '重新载入最新区域' }))
      await waitFor(() =>
        expect((within(directionEditor).getByRole('textbox', { name: '方向向量' }) as HTMLInputElement).value).toBe(
          '[0,1,0]'
        )
      )
      fireEvent.change(within(directionEditor).getByRole('textbox', { name: '方向向量' }), {
        target: { value: '[1,0,0]' }
      })
      fireEvent.click(within(directionEditor).getByRole('button', { name: '保存主方向' }))
      await waitFor(() => expect(screen.queryByRole('region', { name: '编辑出模方向' })).toBeNull())

      const savedDirection = api.mock.calls.filter(
        ([request]) => request.path.endsWith('/direction') && request.body?.forming_scope_id === 'MAIN'
      )

      expect(savedDirection).toHaveLength(3)
      expect(savedDirection[0][0].body).toEqual({ action: 'stage', forming_scope_id: 'MAIN', draw_direction: [1, 0, 0], mechanism_kind: 'none', geometry_refs: refs, undercut_geometry_refs: [], ...mainPins })
      expect(savedDirection[2][0].body).toEqual({
        forming_scope_id: 'MAIN',
        action: 'stage',
        draw_direction: [1, 0, 0],
        mechanism_kind: 'none', geometry_refs: refs, undercut_geometry_refs: [],
        expected_revision: Number(savedDirection[1][0].body?.expected_revision) + 1,
        expected_snapshot_id: 'discovery-raced'
      })
      await waitFor(() => expect(document.querySelector('canvas')).not.toBeNull())
      pick(0)
      fireEvent.click(screen.getByRole('tab', { name: /特征点/ }))
      await screen.findByText('带孔 BOSS 柱 · 1 组待确认')
      const pending = expand('带孔 BOSS 柱 · 1 组待确认')
      fireEvent.click(within(pending).getByRole('checkbox', { name: '选择 BOSS_1' }))
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '确认选中组（1）' })) })
      await screen.findByText('已确认特征 · 1 个实例')
      expect(screen.queryByRole('checkbox', { name: '选择 BOSS_1' })).toBeNull()
      const featurePins = { expected_revision: state.revision, expected_snapshot_id: state.snapshot_id }
      const confirmedSummary = screen.getByText('带孔 BOSS 柱 · 1 个实例')

      // Clear the previously selected pending identity before opening its confirmed category.
      fireEvent.keyDown(window, { key: 'Escape' })
      await waitFor(() => expect(confirmedSummary.closest('details')!.open).toBe(false))
      fireEvent.click(confirmedSummary)

      fireEvent.click(await screen.findByRole('button', { name: '编辑' }))
      const editor = await screen.findByRole('region', { name: '编辑特征选面' })
      expect(within(editor).getByText(/已选 1 个面/)).toBeTruthy()
      ray.mockImplementation(object => (object.type === 'Mesh' ? ([{ faceIndex: 2 }] as never) : []))
      fireEvent.pointerDown(canvas, { button: 0, clientX: 100, clientY: 100 })
      fireEvent.pointerUp(canvas, { button: 0, clientX: 100, clientY: 100 })
      expect(within(editor).getByText(/已选 2 个面 · 新增 1/)).toBeTruthy()
      expect(document.querySelector('[data-review-object="BOSS_1"]')?.textContent).toContain('关联面 2 个')
      ray.mockReturnValue([])
      fireEvent.pointerDown(canvas, { button: 0, clientX: 100, clientY: 100 })
      fireEvent.pointerUp(canvas, { button: 0, clientX: 100, clientY: 100 })
      expect(within(editor).getByText(/已选 2 个面 · 新增 1/)).toBeTruthy()
      fireEvent.click(within(editor).getByRole('button', { name: '保存选面' }))
      await screen.findByText('保存失败，请重试')
      expect(within(editor).getByText(/已选 2 个面/)).toBeTruthy()
      const readsBeforeProgress = readJsonFile.mock.calls.length
      view.rerender(
        <DfmViewerPane
          target={{
            projectId: project,
            manifestPath: '/project/viewer.json',
            status: initialStatus,
            revision: state.revision
          }}
        />
      )
      expect(within(editor).getByText(/已选 2 个面/)).toBeTruthy()
      expect(readJsonFile.mock.calls).toHaveLength(readsBeforeProgress)
      fireEvent.click(within(editor).getByRole('button', { name: '保存选面' }))
      await waitFor(() => expect(screen.queryByRole('region', { name: '编辑特征选面' })).toBeNull())
      await screen.findByText('已确认特征 · 0 个实例')
      await screen.findByText('带孔 BOSS 柱 · 1 组待确认')
      const returned = expand('带孔 BOSS 柱 · 1 组待确认')
      expect(readJsonFile.mock.calls.some(([path]) => path === '/project/discovery-viewer.json')).toBe(true)
      expect(within(returned).getByRole('checkbox', { name: '选择 BOSS_1' })).toBeTruthy()
      const edits = api.mock.calls.filter(([request]) => request.method === 'PATCH')
      expect(edits).toHaveLength(2)
      expect(edits[1][0].body).toEqual({
        ...featurePins,
        geometry_refs: refs.slice(0, 2)
      })
    }
  )
})
