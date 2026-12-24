import { useEffect, useRef, useState } from 'react'
import { useI18n } from '../../i18n'
import { isImeComposing } from '../../shortcuts'
import { DawModal } from './DawModal'

export interface DawConfirmOptions {
  title?: string
  confirmLabel?: string
  cancelLabel?: string
  danger?: boolean
}

export interface DawPromptOptions {
  title?: string
  placeholder?: string
  confirmLabel?: string
  cancelLabel?: string
}

type DialogRequest =
  | {
      kind: 'confirm'
      message: string
      options: DawConfirmOptions
      resolve: (value: boolean) => void
    }
  | {
      kind: 'prompt'
      message: string
      defaultValue: string
      options: DawPromptOptions
      resolve: (value: string | null) => void
    }

type DialogListener = (req: DialogRequest) => void

const listeners = new Set<DialogListener>()
const pendingQueue: DialogRequest[] = []

function enqueueDialog(req: DialogRequest) {
  const first = listeners.values().next().value as DialogListener | undefined
  if (first) {
    first(req)
  } else {
    pendingQueue.push(req)
  }
}

/** Non-blocking dark DAW confirmation dialog replacing `window.confirm`. */
export function dawConfirm(message: string, options: DawConfirmOptions = {}): Promise<boolean> {
  return new Promise<boolean>(resolve => {
    enqueueDialog({ kind: 'confirm', message, options, resolve })
  })
}

/** Non-blocking dark DAW text input dialog replacing `window.prompt`. */
export function dawPrompt(
  message: string,
  defaultValue = '',
  options: DawPromptOptions = {},
): Promise<string | null> {
  return new Promise<string | null>(resolve => {
    enqueueDialog({ kind: 'prompt', message, defaultValue, options, resolve })
  })
}

/** Mount once at app root (`App.tsx` and `SubWindowApp.tsx`) to serve `dawConfirm` / `dawPrompt`. */
export function DawDialogHost() {
  const { t } = useI18n()
  const [queue, setQueue] = useState<DialogRequest[]>([])
  const [inputValue, setInputValue] = useState('')
  const inputRef = useRef<HTMLInputElement | null>(null)
  const settledRef = useRef<WeakSet<DialogRequest>>(new WeakSet())
  const queueRef = useRef<DialogRequest[]>([])
  queueRef.current = queue

  useEffect(() => {
    const onRequest: DialogListener = req => {
      setQueue(prev => [...prev, req])
    }
    listeners.add(onRequest)
    if (pendingQueue.length) {
      const drained = pendingQueue.splice(0, pendingQueue.length)
      setQueue(prev => [...prev, ...drained])
    }
    return () => {
      listeners.delete(onRequest)
      for (const req of queueRef.current) {
        if (settledRef.current.has(req)) continue
        settledRef.current.add(req)
        if (req.kind === 'confirm') req.resolve(false)
        else req.resolve(null)
      }
    }
  }, [])

  const current = queue[0] || null

  useEffect(() => {
    if (!current || current.kind !== 'prompt') return
    setInputValue(current.defaultValue)
    const id = window.requestAnimationFrame(() => {
      inputRef.current?.focus()
      inputRef.current?.select()
    })
    return () => window.cancelAnimationFrame(id)
  }, [current])

  if (!current) return null

  function finishConfirm(result: boolean) {
    if (!current || current.kind !== 'confirm' || settledRef.current.has(current)) return
    settledRef.current.add(current)
    current.resolve(result)
    setQueue(prev => (prev[0] === current ? prev.slice(1) : prev))
  }

  function finishPrompt(result: string | null) {
    if (!current || current.kind !== 'prompt' || settledRef.current.has(current)) return
    settledRef.current.add(current)
    current.resolve(result)
    setQueue(prev => (prev[0] === current ? prev.slice(1) : prev))
  }

  const title =
    current.options.title ||
    (current.kind === 'confirm' ? t('Confirm') : t('Input'))

  return (
    <DawModal
      open
      title={title}
      width={400}
      className="bdf-system-dialog"
      onClose={() => (current.kind === 'confirm' ? finishConfirm(false) : finishPrompt(null))}
      footer={
        <>
          <span />
          <div className="bdf-dialog-actions">
            <button
              type="button"
              className="bdf-btn"
              data-testid="daw-dialog-cancel"
              onClick={() => (current.kind === 'confirm' ? finishConfirm(false) : finishPrompt(null))}
            >
              {current.options.cancelLabel || t('Cancel')}
            </button>
            <button
              type="button"
              className={`bdf-btn ${current.kind === 'confirm' && current.options.danger ? 'danger' : 'primary'}`}
              data-testid="daw-dialog-confirm"
              onClick={() => (current.kind === 'confirm' ? finishConfirm(true) : finishPrompt(inputValue))}
            >
              {current.options.confirmLabel || t('Confirm')}
            </button>
          </div>
        </>
      }
    >
      <div className="bdf-dialog-message" data-testid="daw-dialog-message">
        {current.message}
      </div>
      {current.kind === 'prompt' && (
        <input
          ref={inputRef}
          type="text"
          className="bdf-dialog-input"
          data-testid="daw-dialog-input"
          placeholder={current.options.placeholder}
          value={inputValue}
          onChange={event => setInputValue(event.target.value)}
          onKeyDown={event => {
            if (isImeComposing(event)) return
            if (event.key === 'Enter') {
              event.preventDefault()
              finishPrompt(inputValue)
            }
          }}
        />
      )}
    </DawModal>
  )
}
