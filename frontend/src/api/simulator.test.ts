import { afterEach, describe, expect, it, vi } from 'vitest'
import { webClient } from './client'
import { simulatorApi } from './simulator'

vi.mock('./client', () => ({ webClient: { post: vi.fn() } }))
const post = vi.mocked(webClient.post)

afterEach(() => post.mockReset())

describe('what the simulator says when it refuses', () => {
  it('is the sentence the server sent with the error status', async () => {
    const refusal = Object.assign(new Error('Request failed with status code 404'), {
      response: { status: 404, data: { status: 'error', message: 'No history for this day.' } },
    })
    post.mockRejectedValue(refusal)
    await expect(simulatorApi.day('2026-12-31')).rejects.toThrow('No history for this day.')
    await expect(simulatorApi.remove('a')).rejects.toThrow('No history for this day.')
  })

  it('names the next step when nothing answered', async () => {
    post.mockRejectedValue(new Error('Network Error'))
    await expect(simulatorApi.calendar()).rejects.toThrow('Check that OpenAlgo is running')
  })
})
