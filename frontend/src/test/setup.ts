import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach, vi } from 'vitest'

// Cleanup after each test case
afterEach(() => {
  cleanup()
})

// Web Storage on Node 25 and later.
//
// Those releases define their own global localStorage and sessionStorage,
// which read as undefined unless Node is started with --localstorage-file, and
// they shadow jsdom's. Every test touching storage then failed locally while CI
// (Node 20 to 24) passed. An in-memory store stands in only when that happens,
// with its methods on Storage.prototype so a test can still stub them there.
if (!globalThis.localStorage) {
  const data = new WeakMap<object, Map<string, string>>()
  const of = (s: object) => {
    let m = data.get(s)
    if (!m) {
      m = new Map()
      data.set(s, m)
    }
    return m
  }
  const proto = globalThis.Storage.prototype
  Object.defineProperties(proto, {
    length: {
      configurable: true,
      get(this: object) {
        return of(this).size
      },
    },
    clear: {
      configurable: true,
      writable: true,
      value(this: object) {
        of(this).clear()
      },
    },
    getItem: {
      configurable: true,
      writable: true,
      value(this: object, k: string) {
        return of(this).get(k) ?? null
      },
    },
    key: {
      configurable: true,
      writable: true,
      value(this: object, i: number) {
        return [...of(this).keys()][i] ?? null
      },
    },
    removeItem: {
      configurable: true,
      writable: true,
      value(this: object, k: string) {
        of(this).delete(k)
      },
    },
    setItem: {
      configurable: true,
      writable: true,
      value(this: object, k: string, v: string) {
        of(this).set(k, String(v))
      },
    },
  })
  // A Proxy so the stored keys show up as properties, as in a browser:
  // Object.keys(localStorage) lists them, and localStorage[key] reads one.
  const storage = () => {
    const target = Object.create(proto)
    const proxy = new Proxy(target, {
      ownKeys: (target) => [...of(proxyOf.get(target) ?? target).keys()],
      getOwnPropertyDescriptor: (target, key) => {
        const m = of(proxyOf.get(target) ?? target)
        return typeof key === 'string' && m.has(key)
          ? { value: m.get(key), enumerable: true, configurable: true, writable: true }
          : undefined
      },
      get: (target, key, receiver) => {
        if (typeof key === 'string' && !(key in proto)) {
          const m = of(receiver)
          if (m.has(key)) return m.get(key)
        }
        return Reflect.get(target, key, receiver)
      },
    })
    proxyOf.set(target, proxy)
    return proxy
  }
  // Storage methods run with `this` = the proxy, so data is keyed by the proxy;
  // the proxy traps receive the target and look the proxy up here.
  const proxyOf = new WeakMap<object, object>()
  for (const name of ['localStorage', 'sessionStorage'] as const) {
    const s = storage()
    Object.defineProperty(globalThis, name, { configurable: true, value: s })
  }
}

// Mock window.matchMedia for tests
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})

// Mock ResizeObserver.
//
// A real class, not vi.fn().mockImplementation(). A vi.fn mock cannot be
// called with `new` here, and @floating-ui constructs one directly, so any
// test that opened a Radix dropdown, select or popover died on
// "is not a constructor" from inside autoUpdate.
class MockResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
window.ResizeObserver = MockResizeObserver as unknown as typeof ResizeObserver

// Mock IntersectionObserver.
//
// A real class, for exactly the reason ResizeObserver above is one: a
// vi.fn().mockImplementation() cannot be called with `new`, so any component
// that observes an element to find out whether it is on screen died on
// "is not a constructor" inside its mount effect, before the assertion ran.
//
// It never reports, which means a component that gates behaviour on visibility
// keeps whatever it assumed on mount. Those components assume visible, because
// a real observer reports the current state on its first callback and no
// observer at all must not leave a card mute forever.
class MockIntersectionObserver {
  readonly root = null
  readonly rootMargin = ''
  readonly thresholds: number[] = []
  observe() {}
  unobserve() {}
  disconnect() {}
  takeRecords(): IntersectionObserverEntry[] {
    return []
  }
}
window.IntersectionObserver = MockIntersectionObserver as unknown as typeof IntersectionObserver

// Mock scrollTo
window.scrollTo = vi.fn()

// Pointer-capture and scrollIntoView are used by Radix's Select, Dropdown and
// Popover primitives but are not implemented by jsdom, so without these any
// test that opens one dies with "target.hasPointerCapture is not a function"
// before the assertion runs.
window.HTMLElement.prototype.hasPointerCapture = vi.fn(() => false)
window.HTMLElement.prototype.setPointerCapture = vi.fn()
window.HTMLElement.prototype.releasePointerCapture = vi.fn()
window.HTMLElement.prototype.scrollIntoView = vi.fn()

// Mock clipboard API
Object.assign(navigator, {
  clipboard: {
    writeText: vi.fn().mockImplementation(() => Promise.resolve()),
    readText: vi.fn().mockImplementation(() => Promise.resolve('')),
  },
})
