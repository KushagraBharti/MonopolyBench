import { useEffect, useRef, useState } from 'react'

async function copy(value: string) {
  if (navigator.clipboard?.writeText) return navigator.clipboard.writeText(value)
  // LAN instances served over HTTP may lack the Clipboard API.
  const opener = document.activeElement
  const field = document.createElement('textarea')
  field.value = value
  field.style.cssText = 'position:fixed;opacity:0'
  document.body.appendChild(field)
  try {
    field.select()
    if (!document.execCommand('copy')) throw new Error('Copy unavailable')
  } finally {
    field.remove()
    if (opener instanceof HTMLElement) opener.focus()
  }
}

export function CopyButton({ value, label }: { value: string | null; label: string }) {
  const [notice, setNotice] = useState('')
  const timer = useRef<number>(undefined)
  useEffect(() => () => window.clearTimeout(timer.current), [])

  async function handleCopy() {
    if (!value) return
    try {
      await copy(value)
      setNotice('Copied')
    } catch {
      setNotice('Copy failed')
    }
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => setNotice(''), 1500)
  }

  return <button type="button" onClick={handleCopy} disabled={!value} aria-label={notice || `Copy ${label}`} aria-live="polite"
    className="shrink-0 min-h-6 rounded-[2px] border border-black/20 bg-neo-yellow/80 px-2 text-[10px] font-bold uppercase text-black hover:bg-neo-yellow disabled:cursor-not-allowed disabled:bg-gray-100 disabled:text-gray-500">
    {notice || 'Copy'}
  </button>
}
