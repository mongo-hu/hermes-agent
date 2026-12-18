import { describe, expect, it } from 'vitest'

import type { ReviewContext } from './dfm-review'
import { canFinishDirectionLocally, captureReviewEdit, formingScopeModified, geometryRefsEqual, reviewEditUnchanged } from './dfm-review-edits'

function context(): ReviewContext {
  const refs = [1, 2].map(index => ({
    kind: 'face' as const,
    index,
    input_sha256: 'input',
    topology_snapshot_id: 'topology'
  }))

  return {
    project_id: 'project',
    revision: 1,
    snapshot_id: 'review-A',
    review_groups: [],
    features: [
      {
        feature_id: 'BOSS',
        kind: 'hollow_boss',
        confidence: 1,
        properties: { geometry_refs: refs, parts: { outer_wall: [refs[0]] } }
      }
    ],
    forming_scopes: [
      { forming_scope_id: 'SIDE', kind: 'undercut', mode: 'local', draw_direction: [0, 0, 1], geometry_refs: refs,
        mechanism_kind: 'slider', undercut_geometry_refs: [refs[0]], candidate_solutions: [], coordinate_system: 'model', direction_source: 'user_confirmed' }
    ],
    annotations: [
      { annotation_id: 'LOOK', kind: 'appearance', value: 'appearance', status: 'active', geometry_refs: refs }
    ]
  }
}

describe('review edit conflict boundaries', () => {
  it('skips unchanged drafts while still submitting first-time main and local approvals', () => {
    const local = context().forming_scopes[0]
    expect(canFinishDirectionLocally(local, false, 'stage')).toBe(true)
    expect(canFinishDirectionLocally(local, false, 'confirm')).toBe(false)
    expect(canFinishDirectionLocally(local, true, 'stage')).toBe(false)
    const main = { ...local, mode: 'main' as const, status: 'candidate' as const }
    expect(canFinishDirectionLocally(main, false, 'stage')).toBe(false)
    expect(canFinishDirectionLocally({ ...main, status: 'confirmed' }, false, 'stage')).toBe(true)
  })
  it('treats reordered faces and equivalent vectors as an unchanged proposal, separately from approval', () => {
    const scope = context().forming_scopes[0]
    expect(formingScopeModified(scope, { ...scope, geometry_refs: [...scope.geometry_refs].reverse(),
      status: 'confirmed', direction_source: 'user_confirmed' }, '[0,0,8]', 'slider')).toBe(false)
    expect(formingScopeModified(scope, scope, '[0,1,0]', 'slider')).toBe(true)
    expect(formingScopeModified(scope, scope, '[0,0,1]', 'lifter')).toBe(true)
    expect(formingScopeModified(scope, { ...scope, undercut_geometry_refs: [] }, '[0,0,1]', 'slider')).toBe(true)
    expect(formingScopeModified(scope, scope, 'invalid', 'slider')).toBe(true)
  })

  it('checks complete topology identity when comparing geometry membership', () => {
    const refs = context().features[0].properties.geometry_refs!
    expect(geometryRefsEqual(refs, [...refs].reverse())).toBe(true)
    expect(geometryRefsEqual(refs, refs.map(ref => ({ ...ref, topology_snapshot_id: 'another' })))).toBe(false)
  })
  it('allows a newer review of the same target without depending on unrelated groups', () => {
    const old = context()
    const base = captureReviewEdit(old, 'scope', 'SIDE')
    const latest = context()
    latest.revision++
    latest.snapshot_id = 'review-B'
    latest.review_groups.push({
      review_group_id: 'unrelated',
      kind: 'ordinary_structure',
      target_refs: ['BOSS'],
      status: 'confirmed'
    })
    latest.forming_scopes[0].geometry_refs.reverse()
    expect(reviewEditUnchanged(base, latest)).toBe(true)
  })

  it('protects both surface collections and the mechanism even when direction is unchanged', () => {
    const original = context()
    const base = captureReviewEdit(original, 'scope', 'SIDE')
    const latest = context()
    latest.forming_scopes[0].undercut_geometry_refs = [latest.features[0].properties.geometry_refs![1]]
    expect(reviewEditUnchanged(base, latest)).toBe(false)
    latest.forming_scopes[0] = { ...context().forming_scopes[0], mechanism_kind: 'lifter' }
    expect(reviewEditUnchanged(base, latest)).toBe(false)
  })

  it('detects a changed or removed direction target instead of replacing its vector', () => {
    const base = captureReviewEdit(context(), 'scope', 'SIDE')
    const latest = context()
    latest.forming_scopes[0].draw_direction = [0, 1, 0]
    expect(reviewEditUnchanged(base, latest)).toBe(false)
    latest.forming_scopes = []
    expect(reviewEditUnchanged(base, latest)).toBe(false)
  })

  it('keeps equal face numbers in a different model or topology separate', () => {
    const base = captureReviewEdit(context(), 'feature', 'BOSS')
    const latest = context()
    latest.features[0].properties.geometry_refs![0].topology_snapshot_id = 'other-topology'
    expect(reviewEditUnchanged(base, latest)).toBe(false)
  })

  it('detects part edits and annotation changes even when their face counts match', () => {
    const original = context()
    const base = captureReviewEdit(original, 'feature', 'BOSS')
    const latest = context()
    latest.features[0].properties.parts = { outer_wall: [latest.features[0].properties.geometry_refs![1]] }
    expect(reviewEditUnchanged(base, latest)).toBe(false)
    const annotation = captureReviewEdit(original, 'annotation', 'LOOK')
    latest.annotations[0].value = 'non_appearance'
    expect(reviewEditUnchanged(annotation, latest)).toBe(false)
  })
})
