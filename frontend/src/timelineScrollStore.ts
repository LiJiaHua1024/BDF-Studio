let liveScrollTicks = 0
const scrollListeners = new Set<(scrollTicks: number, sourceId?: string) => void>()

export function getLiveScrollTicks(): number {
  return liveScrollTicks
}

export function setLiveScrollTicks(scrollTicks: number): void {
  liveScrollTicks = scrollTicks
}

export function publishTimelineScroll(scrollTicks: number, sourceId?: string): void {
  liveScrollTicks = scrollTicks
  for (const listener of scrollListeners) {
    listener(scrollTicks, sourceId)
  }
}

export function subscribeTimelineScroll(listener: (scrollTicks: number, sourceId?: string) => void): () => void {
  scrollListeners.add(listener)
  return () => {
    scrollListeners.delete(listener)
  }
}
