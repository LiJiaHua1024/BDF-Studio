import type { BusTrack, EffectInstance, Project, SendRoute, Track } from './types'

export const MASTER_OUTPUT_TARGET = 'master'

export type RoutingOwner = Track | BusTrack

export interface RoutingEdgePlan {
  sourceId: string
  target: string
  kind: 'direct' | 'send'
  sendId?: string
  arrivalSeconds: number
  delaySeconds: number
}

export interface RoutingLatencyPlan {
  edges: Record<string, RoutingEdgePlan>
  busInputLatencySeconds: Record<string, number>
  busOutputLatencySeconds: Record<string, number>
  masterInputLatencySeconds: number
}

export function routingOutputTarget(owner: { output_target?: string } | null | undefined): string {
  return String(owner?.output_target || MASTER_OUTPUT_TARGET).trim() || MASTER_OUTPUT_TARGET
}

export function activeSends(owner: { sends?: SendRoute[] } | null | undefined): SendRoute[] {
  return (owner?.sends || []).filter(send => Number(send.level) > 0)
}

export function routingOwners(project: Project): RoutingOwner[] {
  return [...(project.tracks || []), ...(project.buses || [])]
}

function ownerLabel(owner: RoutingOwner): string {
  return 'type' in owner && owner.type === 'bus' ? 'bus' : 'track'
}

function downstreamBusTargets(owner: RoutingOwner, includeInactiveSends = false): string[] {
  const targets: string[] = []
  const direct = routingOutputTarget(owner)
  if (direct !== MASTER_OUTPUT_TARGET) targets.push(direct)
  const sends = includeInactiveSends ? (owner.sends || []) : activeSends(owner)
  for (const send of sends) {
    const target = String(send.target_bus_id || '').trim()
    if (target && !targets.includes(target)) targets.push(target)
  }
  return targets
}

export function validateProjectRouting(project: Project, includeInactiveSendEdges = false): string[] {
  const errors: string[] = []
  const tracks = project.tracks || []
  const buses = project.buses || []
  const seen = new Set<string>()
  for (const owner of [...tracks, ...buses]) {
    if (seen.has(owner.id)) errors.push(`duplicate routing id: ${owner.id}`)
    seen.add(owner.id)
  }
  const busIds = new Set(buses.map(bus => bus.id))
  for (const bus of buses) {
    if (!Number.isFinite(Number(bus.volume)) || Number(bus.volume) < 0 || Number(bus.volume) > 2) errors.push(`bus ${bus.name} volume must be within [0, 2]`)
    if (!Number.isFinite(Number(bus.pan)) || Number(bus.pan) < -1 || Number(bus.pan) > 1) errors.push(`bus ${bus.name} pan must be within [-1, 1]`)
  }
  for (const owner of [...tracks, ...buses]) {
    const label = ownerLabel(owner)
    const direct = routingOutputTarget(owner)
    if (direct === owner.id) errors.push(`${label} ${owner.name} cannot output to itself`)
    if (direct !== MASTER_OUTPUT_TARGET && !busIds.has(direct)) errors.push(`${label} ${owner.name} outputs to missing bus: ${direct}`)
    const sendTargets = new Set<string>()
    const sendIds = new Set<string>()
    for (const send of owner.sends || []) {
      const sendId = String(send.id || '').trim()
      if (!sendId) errors.push(`${label} ${owner.name} has an empty send id`)
      if (sendIds.has(sendId)) errors.push(`${label} ${owner.name} has duplicate send id: ${sendId}`)
      sendIds.add(sendId)
      const target = String(send.target_bus_id || '').trim()
      if (!target) errors.push(`${label} ${owner.name} has an empty send target`)
      else {
        if (target === owner.id) errors.push(`${label} ${owner.name} cannot send to itself`)
        if (!busIds.has(target)) errors.push(`${label} ${owner.name} sends to missing bus: ${target}`)
        if (sendTargets.has(target)) errors.push(`${label} ${owner.name} has duplicate sends to bus: ${target}`)
        sendTargets.add(target)
      }
      if (!Number.isFinite(Number(send.level)) || Number(send.level) < 0 || Number(send.level) > 2) errors.push(`${label} ${owner.name} send level must be within [0, 2]`)
    }
  }

  const edges = new Map<string, Set<string>>()
  for (const bus of buses) edges.set(bus.id, new Set(downstreamBusTargets(bus, includeInactiveSendEdges).filter(target => busIds.has(target))))
  const visiting = new Set<string>()
  const visited = new Set<string>()
  const visit = (node: string, path: string[]) => {
    if (visited.has(node)) return
    if (visiting.has(node)) {
      const start = Math.max(0, path.indexOf(node))
      errors.push(`bus routing cycle detected: ${path.slice(start).join(' -> ')}`)
      return
    }
    visiting.add(node)
    for (const target of edges.get(node) || []) visit(target, [...path, target])
    visiting.delete(node)
    visited.add(node)
  }
  for (const bus of buses) visit(bus.id, [bus.id])
  return [...new Set(errors)]
}

export function busTopology(project: Project): BusTrack[] {
  const errors = validateProjectRouting(project)
  if (errors.length) throw new Error(errors[0])
  const buses = project.buses || []
  const orderIndex = new Map(buses.map((bus, index) => [bus.id, index]))
  const indegree = new Map(buses.map(bus => [bus.id, 0]))
  const edges = new Map(buses.map(bus => [bus.id, new Set<string>()]))
  const busIds = new Set(buses.map(bus => bus.id))
  for (const bus of buses) {
    for (const target of downstreamBusTargets(bus)) {
      if (!busIds.has(target) || edges.get(bus.id)!.has(target)) continue
      edges.get(bus.id)!.add(target)
      indegree.set(target, (indegree.get(target) || 0) + 1)
    }
  }
  const queue = buses.filter(bus => (indegree.get(bus.id) || 0) === 0).map(bus => bus.id)
  const ordered: BusTrack[] = []
  const byId = new Map(buses.map(bus => [bus.id, bus]))
  while (queue.length) {
    const id = queue.shift()!
    ordered.push(byId.get(id)!)
    for (const target of [...(edges.get(id) || [])].sort((a, b) => (orderIndex.get(a) || 0) - (orderIndex.get(b) || 0))) {
      indegree.set(target, (indegree.get(target) || 0) - 1)
      if (indegree.get(target) === 0) queue.push(target)
    }
  }
  if (ordered.length !== buses.length) throw new Error('bus routing cycle detected')
  return ordered
}

function cloneWithRoutingPatch(project: Project, ownerId: string, outputTarget: string | undefined, sends: SendRoute[] | undefined): Project {
  const patchOwner = <T extends RoutingOwner>(owner: T): T => {
    if (owner.id !== ownerId) return owner
    return {
      ...owner,
      output_target: outputTarget ?? owner.output_target,
      sends: sends ?? owner.sends,
    }
  }
  return {
    ...project,
    tracks: (project.tracks || []).map(patchOwner),
    buses: (project.buses || []).map(patchOwner),
  }
}

export function routingPatchCreatesCycle(project: Project, ownerId: string, outputTarget?: string, sends?: SendRoute[], includeInactiveSendEdges = false): boolean {
  const candidate = cloneWithRoutingPatch(project, ownerId, outputTarget, sends)
  return validateProjectRouting(candidate, includeInactiveSendEdges).some(error => error.includes('cycle detected'))
}

export function routingEdgeKey(sourceId: string, target: string, kind: 'direct' | 'send', sendId?: string): string {
  return `${sourceId}->${target}:${kind}:${sendId || ''}`
}

interface StructuralEdge {
  sourceId: string
  target: string
  kind: 'direct' | 'send'
  sendId?: string
}

function structuralEdges(owner: RoutingOwner): StructuralEdge[] {
  const edges: StructuralEdge[] = []
  const direct = routingOutputTarget(owner)
  edges.push({ sourceId: owner.id, target: direct, kind: 'direct' })
  for (const send of activeSends(owner)) {
    edges.push({ sourceId: owner.id, target: send.target_bus_id, kind: 'send', sendId: send.id })
  }
  return edges
}

/**
 * Balance limiter lookahead through the acyclic routing graph.
 *
 * A limiter worklet is a real time delay, unlike the non-causal offline renderer.
 * For every summing bus and finally for Master, incoming edge delays are raised
 * to that node's longest upstream arrival time. This preserves the musical
 * alignment of direct, send, nested-bus, chord, and embedded-video paths without
 * delaying the common downstream chain or inventing offline export latency.
 */
export function planRoutingLatency(
  project: Project,
  sampleRate: number,
  latencyForEffects: (effects: EffectInstance[] | undefined, sampleRate: number) => number,
  zeroLatencyDirectMasterSourceIds: string[] = [],
  audibleSourceTrackIds?: Iterable<string>,
): RoutingLatencyPlan {
  const tracks = project.tracks || []
  const buses = project.buses || []
  const edgesOut = new Map<string, RoutingEdgePlan>()
  const trackOutputLatency = new Map(tracks.map(track => [track.id, latencyForEffects(track.effects, sampleRate)]))
  const busInternalLatency = new Map(buses.map(bus => [bus.id, latencyForEffects(bus.effects, sampleRate)]))
  const busById = new Map(buses.map(bus => [bus.id, bus]))
  const fallbackSoloActive = tracks.some(track => track.solo) || Boolean(project.video_track?.solo) || Boolean(project.chord_track?.solo)
  const audibleIds = audibleSourceTrackIds
    ? new Set(audibleSourceTrackIds)
    : new Set(tracks.filter(track => !track.mute && (!fallbackSoloActive || track.solo)).map(track => track.id))
  const allEdges = new Map<string, StructuralEdge[]>()
  for (const track of tracks) {
    if (audibleIds.has(track.id)) allEdges.set(track.id, structuralEdges(track))
  }
  for (const bus of buses) allEdges.set(bus.id, structuralEdges(bus))

  const busInputLatency: Record<string, number> = {}
  const busOutputLatency: Record<string, number> = {}
  const busHasSignal = new Map<string, boolean>()
  const edgeArrival = (edge: StructuralEdge): number | null => {
    if (trackOutputLatency.has(edge.sourceId)) return trackOutputLatency.get(edge.sourceId) || 0
    if (busById.get(edge.sourceId)?.mute) return null
    if (!busHasSignal.get(edge.sourceId)) return null
    return busOutputLatency[edge.sourceId] || 0
  }
  const recordEdges = (incoming: { edge: StructuralEdge; arrival: number }[], nodeInputLatency: number) => {
    for (const item of incoming) {
      const key = routingEdgeKey(item.edge.sourceId, item.edge.target, item.edge.kind, item.edge.sendId)
      edgesOut.set(key, {
        ...item.edge,
        arrivalSeconds: item.arrival,
        delaySeconds: Math.max(0, nodeInputLatency - item.arrival),
      })
    }
  }

  for (const bus of busTopology(project)) {
    const incoming: { edge: StructuralEdge; arrival: number }[] = []
    for (const sourceEdges of allEdges.values()) {
      for (const edge of sourceEdges) {
        if (edge.target !== bus.id) continue
        const arrival = edgeArrival(edge)
        if (arrival !== null) incoming.push({ edge, arrival })
      }
    }
    if (!incoming.length || bus.mute) {
      busHasSignal.set(bus.id, false)
      busInputLatency[bus.id] = 0
      busOutputLatency[bus.id] = 0
      continue
    }
    const inputLatency = Math.max(...incoming.map(item => item.arrival))
    busInputLatency[bus.id] = inputLatency
    busOutputLatency[bus.id] = inputLatency + (busInternalLatency.get(bus.id) || 0)
    busHasSignal.set(bus.id, true)
    recordEdges(incoming, inputLatency)
  }

  const masterIncoming: { edge: StructuralEdge; arrival: number }[] = []
  for (const sourceEdges of allEdges.values()) {
    for (const edge of sourceEdges) {
      if (edge.target !== MASTER_OUTPUT_TARGET) continue
      const arrival = edgeArrival(edge)
      if (arrival !== null) masterIncoming.push({ edge, arrival })
    }
  }
  for (const sourceId of zeroLatencyDirectMasterSourceIds) {
    masterIncoming.push({ edge: { sourceId, target: MASTER_OUTPUT_TARGET, kind: 'direct' }, arrival: 0 })
  }
  const masterLatency = masterIncoming.length ? Math.max(...masterIncoming.map(item => item.arrival)) : 0
  recordEdges(masterIncoming, masterLatency)
  return {
    edges: Object.fromEntries(edgesOut),
    busInputLatencySeconds: busInputLatency,
    busOutputLatencySeconds: busOutputLatency,
    masterInputLatencySeconds: masterLatency,
  }
}
