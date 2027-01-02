import { describe, expect, it } from 'vitest'
import { ownerLockError } from './api'

describe('ownerLockError', () => {
  it("shows the server's own sentence, which names how long entry is paused", () => {
    const message = 'Passcode entry is paused. Try again in 4 hours.'
    expect(ownerLockError({ response: { status: 429, data: { message } } }, 'Try again.')).toBe(
      message
    )
  })

  it.each([
    ['no answer at all', new Error('Network Error')],
    ['an answer without a sentence', { response: { status: 502, data: '<html></html>' } }],
    ['an empty sentence', { response: { data: { message: '' } } }],
  ])('uses the fallback for %s', (_name, err) => {
    expect(ownerLockError(err, 'Could not save. Try again.')).toBe('Could not save. Try again.')
  })
})
