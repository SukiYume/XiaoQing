// 在未缩放的印刷版上检查实际外框、图像比例和版心。
if (location.search === '?check') addEventListener('load', async () => {
  await document.fonts.ready
  const pages  = document.querySelectorAll('.book-page')
  const errors = []
  const flags  = []
  const widths = {}
  let maxError = 0
  const outside = (rect, box) => rect.left < box.left - .5 || rect.top < box.top - .5 || rect.right > box.right + .5 || rect.bottom > box.bottom + .5
  for (const page of pages) {
    const paper = page.getBoundingClientRect()
    const body  = page.querySelector('.body').getBoundingClientRect()
    for (const el of page.querySelectorAll('*')) {
      const rect = el.getBoundingClientRect()
      const name = page.id + ' ' + (el.getAttribute('class') || el.tagName) + ' ' + (el.alt || el.textContent.trim().slice(0, 10))
      if (el instanceof SVGElement && el.tagName !== 'svg') continue
      if (outside(rect, paper)) errors.push(name + ' 越出纸面')
      if (el.parentElement.classList.contains('body') && outside(rect, body)) errors.push(name + ' 越出版心')
      if (el.tagName === 'IMG') {
        if (!el.complete || !el.naturalWidth || !rect.height || !rect.width) {
          errors.push(name + ' 缺图')
          continue
        }
        const src = el.getAttribute('src')
        widths[src] = Math.max(widths[src] || 0, rect.width)
        const error = Math.abs(rect.width * el.naturalHeight / (rect.height * el.naturalWidth) - 1)
        if (error >= .01) errors.push(name + ' 比例失真')
        maxError = Math.max(maxError, error)
      }
      if (el.tagName === 'svg') continue
      for (const node of el.childNodes) {
        if (node.nodeType !== Node.TEXT_NODE || !node.textContent.trim()) continue
        const range = document.createRange()
        range.selectNodeContents(node)
        const lines = Array.from(range.getClientRects())
        if (lines.some(line => outside(line, paper))) errors.push(name + ' 文字越界')
        if (lines.length > 1 && lines.at(-1).width < parseFloat(getComputedStyle(el).fontSize) * 2.05) flags.push(name)
      }
    }
    const items = Array.from(page.querySelector('.body').children).filter(el => getComputedStyle(el).position === 'static')
    for (let i = 1; i < items.length; i++) {
      const gap = items[i].getBoundingClientRect().top - items[i - 1].getBoundingClientRect().bottom
      if (gap < 5) flags.push(page.id + ' 间距 ' + Math.round(gap))
    }
  }
  const summary = document.createElement('output')
  summary.id = 'check'
  summary.textContent = JSON.stringify({pages: pages.length, images: document.images.length, maxError, errors, flags, widths})
  document.body.append(summary)
})
