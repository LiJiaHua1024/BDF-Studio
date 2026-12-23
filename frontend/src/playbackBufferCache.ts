/**
 * Bounded LRU cache for decoded WebAudio AudioBuffers (X-RACE-02).
 *
 * Prevents unbounded tab memory growth when browsing multiple projects by
 * enforcing both an entry cap and an estimated PCM byte budget, and exposing
 * project-switch eviction so buffers belonging to inactive projects are released.
 */

export interface DecodedBufferEntry {
  promise: Promise<AudioBuffer>
  bytes: number
}

export const DEFAULT_MAX_DECODED_BUFFER_ENTRIES = 48
export const DEFAULT_MAX_DECODED_BUFFER_BYTES = 256 * 1024 * 1024 // 256 MiB
const DEFAULT_PENDING_ESTIMATE_BYTES = 8 * 1024 * 1024 // conservative placeholder while decoding

export function estimateAudioBufferBytes(buffer: { length?: number; numberOfChannels?: number } | null | undefined): number {
  if (!buffer) return 0
  const length = Math.max(0, Number(buffer.length) || 0)
  const channels = Math.max(1, Number(buffer.numberOfChannels) || 1)
  return length * channels * 4 // 32-bit float PCM per channel
}

export class PlaybackBufferCache {
  private readonly entries = new Map<string, DecodedBufferEntry>()
  private totalBytes = 0
  private readonly maxEntries: number
  private readonly maxBytes: number

  constructor(
    maxEntries = DEFAULT_MAX_DECODED_BUFFER_ENTRIES,
    maxBytes = DEFAULT_MAX_DECODED_BUFFER_BYTES,
  ) {
    this.maxEntries = Math.max(1, maxEntries)
    this.maxBytes = Math.max(1024, maxBytes)
  }

  get size(): number {
    return this.entries.size
  }

  get bytes(): number {
    return this.totalBytes
  }

  get(url: string): Promise<AudioBuffer> | undefined {
    const entry = this.entries.get(url)
    if (!entry) return undefined
    // Refresh LRU recency.
    this.entries.delete(url)
    this.entries.set(url, entry)
    return entry.promise
  }

  set(url: string, promise: Promise<AudioBuffer>, estimatedBytes = DEFAULT_PENDING_ESTIMATE_BYTES): void {
    const existing = this.entries.get(url)
    if (existing) {
      this.totalBytes = Math.max(0, this.totalBytes - existing.bytes)
      this.entries.delete(url)
    }
    const entry: DecodedBufferEntry = {
      promise,
      bytes: Math.max(0, estimatedBytes),
    }
    this.entries.set(url, entry)
    this.totalBytes += entry.bytes
    this.evictToBudget(new Set([url]))

    promise.then(
      buffer => {
        const current = this.entries.get(url)
        if (!current || current.promise !== promise) return
        const exactBytes = estimateAudioBufferBytes(buffer)
        this.totalBytes = Math.max(0, this.totalBytes - current.bytes + exactBytes)
        current.bytes = exactBytes
        this.evictToBudget(new Set([url]))
      },
      () => {
        const current = this.entries.get(url)
        if (current && current.promise === promise) {
          this.delete(url)
        }
      },
    )
  }

  delete(url: string): boolean {
    const existing = this.entries.get(url)
    if (!existing) return false
    this.totalBytes = Math.max(0, this.totalBytes - existing.bytes)
    this.entries.delete(url)
    return true
  }

  retainOnly(activeUrls: Set<string>): number {
    let evicted = 0
    for (const url of [...this.entries.keys()]) {
      if (!activeUrls.has(url)) {
        this.delete(url)
        evicted += 1
      }
    }
    this.evictToBudget()
    return evicted
  }

  clear(): void {
    this.entries.clear()
    this.totalBytes = 0
  }

  private evictToBudget(protectedUrls?: Set<string>): void {
    for (const url of [...this.entries.keys()]) {
      if (this.entries.size <= this.maxEntries && this.totalBytes <= this.maxBytes) break
      if (protectedUrls?.has(url)) continue
      this.delete(url)
    }
  }
}
