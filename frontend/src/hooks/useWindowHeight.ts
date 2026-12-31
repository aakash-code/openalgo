import { useSyncExternalStore } from 'react'

function subscribe(onChange: () => void): () => void {
  window.addEventListener('resize', onChange)
  return () => window.removeEventListener('resize', onChange)
}

const read = (): number => window.innerHeight

/** The browser window's inner height, kept current as the window is resized. */
export function useWindowHeight(): number {
  return useSyncExternalStore(subscribe, read, () => 900)
}

/**
 * A chart height that fills what the window leaves after `reserved` pixels of
 * page around it, shared by `count` stacked charts, never below `min`.
 */
export function fillHeight(windowHeight: number, reserved: number, count = 1, min = 320): number {
  return Math.max(min, Math.floor((windowHeight - reserved) / count))
}
