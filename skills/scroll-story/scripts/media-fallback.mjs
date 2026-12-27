// Muted inline playback only. Keep the poster and controls outside this slot.
export async function startMutedVideo(slot, sources, { timeoutMs, signal, acceptFrame } = {}) {
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) throw new RangeError('timeoutMs')
  if (!Array.isArray(sources) || sources.some(src => typeof src !== 'string' || !src.trim())) {
    throw new TypeError('sources')
  }
  const attempts = []
  for (const src of new Set(sources)) {
    if (signal?.aborted) return { status: 'aborted', attempts }
    const video = document.createElement('video')
    video.muted = video.defaultMuted = video.playsInline = true
    slot.append(video)

    function release() {
      video.pause()
      video.removeAttribute('src')
      video.load()
      video.remove()
    }

    const status = await new Promise(resolve => {
      const timer = setTimeout(() => finish('timeout'), timeoutMs)
      const abort = () => finish('aborted')
      const fail = () => finish('error')
      let baseline = Infinity
      const started = () => { baseline = video.currentTime }
      function check() {
        if (video.paused || !video.videoWidth || video.readyState < 2 || video.currentTime <= baseline) return
        try {
          if (!acceptFrame || acceptFrame(video) === true) finish('playing')
        } catch {
          finish('probe-error')
        }
      }
      function finish(result) {
        clearTimeout(timer)
        video.removeEventListener('timeupdate', check)
        video.removeEventListener('playing', started)
        video.removeEventListener('error', fail)
        signal?.removeEventListener('abort', abort)
        resolve(result)
      }
      video.addEventListener('timeupdate', check)
      video.addEventListener('playing', started)
      video.addEventListener('error', fail)
      signal?.addEventListener('abort', abort)
      const onReject = error => finish(error.name === 'NotAllowedError' ? 'blocked' : 'error')
      try {
        video.src = src
        video.play().catch(onReject)
      } catch (error) {
        onReject(error)
      }
    })
    attempts.push(status)
    if (status === 'playing' && !signal?.aborted) {
      return { status, attempts, video, release }
    }
    release()
    if (signal?.aborted || status === 'aborted') return { status: 'aborted', attempts }
    if (status === 'blocked') return { status, attempts }
  }
  return { status: 'poster', attempts }
}

// One in-flight sheet and one pending target. A failed draw leaves the last frame intact.
export function createFrameAtlas(canvas, { url, frames, cols, rows, width, height, timeoutMs }) {
  const valid = [frames, cols, rows, width, height, timeoutMs].every(n => Number.isSafeInteger(n) && n > 0)
  const ctx = canvas.getContext('2d')
  if (!valid || !ctx || canvas.width !== width || canvas.height !== height) {
    throw new RangeError('atlas or canvas dimensions')
  }
  const cache = new Map()
  let busy = false, pending, cancel, closed = false

  function load(index) {
    const src = url(index)
    return new Promise((resolve, reject) => {
      const image = new Image()
      const timer = setTimeout(() => finish('timeout'), timeoutMs)
      cancel = () => finish('disposed')
      function finish(error) {
        clearTimeout(timer)
        image.onload = image.onerror = null
        cancel = undefined
        if (error) {
          image.removeAttribute('src')
          reject(new Error(error))
        } else resolve(image)
      }
      image.onload = () => finish(
        image.naturalWidth === width * cols && image.naturalHeight === height * rows
          ? null : 'dimensions'
      )
      image.onerror = () => finish('image')
      image.src = src
    })
  }

  async function drain() {
    busy = true
    while (pending) {
      const job = pending
      pending = undefined
      const page = Math.floor(job.id / (cols * rows))
      const cell = job.id % (cols * rows)
      let result
      try {
        const image = cache.get(page) ?? await load(page)
        if (!closed) {
          cache.delete(page)
          cache.set(page, image)
          if (cache.size > 2) cache.delete(cache.keys().next().value)
          if (!pending) {
            const x = cell % cols * width, y = Math.floor(cell / cols) * height
            ctx.drawImage(image, x, y, width, height, 0, 0, width, height)
            result = 'drawn'
          }
        }
      } catch (error) {
        result = ['timeout', 'image', 'dimensions'].includes(error?.message) ? error.message : 'failed'
      }
      job.done(closed ? 'disposed' : pending ? 'superseded' : result)
    }
    busy = false
  }

  return {
    render(id) {
      if (closed) return Promise.resolve('disposed')
      if (!Number.isInteger(id) || id < 0 || id >= frames) throw new RangeError('frame')
      return new Promise(done => {
        pending?.done('superseded')
        pending = { id, done }
        if (!busy) drain()
      })
    },
    dispose() {
      closed = true
      pending?.done('disposed')
      pending = undefined
      cancel?.()
      cache.clear()
    }
  }
}
