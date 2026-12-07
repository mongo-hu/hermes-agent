import { describe, expect, it } from 'vitest'

import {
  classifyViewerIssueType,
  formatViewerValue,
  groupViewerGapRegions,
  presentViewerIssues,
  summarizeViewerIssueTypes
} from './dfm-viewer-issues'

const CHECK_LABELS_ZH = {
  C_BOSS_DRAFT: '普通凸台拔模角问题',
  C_BOSS_ROOT_FILLET: '普通凸台根部圆角问题',
  C_HOLE_BOTTOM_THK: '一般孔孔底厚度问题',
  C_HOLE_CLEARANCE: '一般孔孔边距/孔间距问题',
  C_HOLE_DRAFT: '一般孔孔壁拔模角问题',
  C_HOLE_THIN_STEEL: '一般孔薄钢问题',
  C_RIB_DRAFT: '加强筋拔模角问题',
  C_RIB_HEIGHT_RATIO: '加强筋高度比问题',
  C_RIB_ROOT_FILLET: '加强筋根部圆角问题',
  C_RIB_THK_RATIO: '加强筋厚度比问题',
  C_HOLLOW_BOSS_BOTTOM_THK: '带孔 BOSS 柱孔底厚度问题',
  C_HOLLOW_BOSS_DRAFT: '带孔 BOSS 柱拔模角问题',
  C_HOLLOW_BOSS_FILLET: '带孔 BOSS 柱圆角问题',
  C_HOLLOW_BOSS_HOLE_DEPTH: '带孔 BOSS 柱孔芯深度问题',
  C_HOLLOW_BOSS_THIN_STEEL: '带孔 BOSS 柱薄钢问题',
  C_HOLLOW_BOSS_WALL_THK: '带孔 BOSS 柱柱壁问题',
  C_WALL_DRAFT: '主体壁拔模角问题',
  C_WALL_FILLET: '主体壁圆角问题',
  C_WALL_THK_RANGE: '主体壁厚范围问题',
  C_WALL_THK_TRANSITION: '主体壁厚过渡问题'
}

describe('thin steel regions', () => {
  it('uses one card and the union of both split supports without joining other snapshots', () => {
    const raw = [
      { check_id: 'C_WALL_SPACING', physical_region_id: 'R1', source_snapshot_id: 'S1', geometry_refs: [{index:19}] },
      { check_id: 'C_HOLLOW_BOSS_SPACING', physical_region_id: 'R1', source_snapshot_id: 'S1', geometry_refs: [{index:20}] },
      { check_id: 'C_RIB_SPACING', physical_region_id: 'R2', source_snapshot_id: 'S1', geometry_refs: [{index:15}] },
      { check_id: 'C_WALL_SPACING', physical_region_id: 'R1', source_snapshot_id: 'S2', geometry_refs: [{index:19}] }
    ]
    const display = presentViewerIssues(raw)
    expect(display).toHaveLength(3)
    expect(display[0].geometry_refs).toEqual([{index:19}, {index:20}])
    expect(summarizeViewerIssueTypes(display)).toEqual([{issue_type_id:'thin_steel', label:'薄钢问题', count:3}])
    expect(raw).toHaveLength(4)
  })
  it('groups coincident regions without dropping related Check verdicts', () => {
    const wall = { check_id: 'C_WALL_SPACING', physical_region_id: 'gap-1' }
    const boss = { check_id: 'C_HOLLOW_BOSS_SPACING', physical_region_id: 'gap-1' }
    const rib = { check_id: 'C_RIB_SPACING', physical_region_id: 'gap-2' }
    const groups = groupViewerGapRegions([wall, boss, rib, { check_id: 'C_RIB_DRAFT' }])
    expect(groups.map(g => g.members)).toEqual([[wall, boss], [rib]])
    for (const issue of [wall, boss, rib]) expect(classifyViewerIssueType(issue)[1]).toContain('薄钢')
  })
})

describe('formatViewerValue', () => {
  it('shows numeric intervals instead of object strings', () => {
    expect(formatViewerValue({ lower: 0.2, upper: 0.25 })).toBe('[0.2, 0.25]')
  })

  it('retains enough precision near a failed threshold', () => {
    expect(formatViewerValue(0.4999999999)).toBe('0.4999999999')
  })
})

describe('summarizeViewerIssueTypes', () => {
  it('localizes historical boss IDs without replacing their stored identity', () => {
    const historicalLabels = [
      ['C_SCREW_BOSS_BOTTOM_THK', '带孔 BOSS 柱孔底厚度问题'],
      ['C_SCREW_BOSS_DRAFT', '带孔 BOSS 柱拔模角问题'],
      ['C_SCREW_BOSS_FILLET', '带孔 BOSS 柱圆角问题'],
      ['C_SCREW_BOSS_HOLE_DEPTH', '带孔 BOSS 柱孔芯深度问题'],
      ['C_SCREW_BOSS_THIN_STEEL', '带孔 BOSS 柱薄钢问题'],
      ['C_SCREW_BOSS_WALL_THK', '带孔 BOSS 柱柱壁问题']
    ]

    for (const [oldId, label] of historicalLabels) {
      const original = { check_id: oldId, issue_type_label: '螺钉柱旧显示名' }
      expect(classifyViewerIssueType(original)).toEqual([oldId, label])
      expect(classifyViewerIssueType({ issue_type_id: oldId })).toEqual([oldId, label])
      expect(original).toEqual({ check_id: oldId, issue_type_label: '螺钉柱旧显示名' })
    }

    const unrelated = 'LEGACY.C_SCREW_BOSS_HOLE_DEPTH'
    expect(classifyViewerIssueType({ check_id: unrelated })).toEqual([unrelated, unrelated])
  })

  it('localizes every injection check, including raw labels in existing artifacts', () => {
    for (const [checkId, label] of Object.entries(CHECK_LABELS_ZH)) {
      expect(
        classifyViewerIssueType({
          check_id: checkId,
          issue_type_id: `legacy.${checkId.toLowerCase()}`,
          issue_type_label: checkId
        })
      ).toEqual([`legacy.${checkId.toLowerCase()}`, label])
    }
  })

  it('groups failed results by business Check without using severity', () => {
    expect(
      summarizeViewerIssueTypes([
        {
          check_id: 'check.main_wall_minimum_draft',
          metric_id: 'injection.geometry.draft'
        },
        {
          check_id: 'check.main_wall_minimum_thickness',
          metric_id: 'injection.geometry.wall_thickness'
        },
        {
          check_id: 'check.main_wall_minimum_thickness',
          metric_id: 'injection.geometry.wall_thickness'
        }
      ])
    ).toEqual([
      { count: 1, issue_type_id: 'check.main_wall_minimum_draft', label: '拔模角问题' },
      { count: 2, issue_type_id: 'check.main_wall_minimum_thickness', label: '壁厚问题' }
    ])
  })

  it('falls back to the technical metric for older viewer artifacts', () => {
    expect(summarizeViewerIssueTypes([{ metric_id: 'injection.geometry.undercut' }])).toEqual([
      { count: 1, issue_type_id: 'injection.geometry.undercut', label: '倒扣问题' }
    ])
  })
})
