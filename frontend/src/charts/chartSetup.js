import { Chart as ChartJS, registerables } from 'chart.js'

ChartJS.register(...registerables)

export const CHART_FONT = { family: 'Inter, sans-serif' }

// Week labels such as "W47" get their dates on a second, grey line under the axis (KRCS 30 Nov 2026).
// The year is the most recent one in which that week has already started.
const WEEK = /^W(\d{1,2})$/
const fmtDay = (d, month) => d.toLocaleDateString('en-GB', month ? { day: 'numeric', month: 'short' } : { day: 'numeric' })

export function weekStartOf(label) {
  const m = WEEK.exec(String(label || '').trim())
  if (!m) return null
  const week = Number(m[1])
  const today = new Date()
  for (const year of [today.getFullYear() + 1, today.getFullYear(), today.getFullYear() - 1]) {
    const jan4 = new Date(year, 0, 4)
    const monday = new Date(jan4)
    monday.setDate(jan4.getDate() - ((jan4.getDay() + 6) % 7) + (week - 1) * 7)
    if (monday <= today) return monday
  }
  return null
}

export function weekDates(label) {
  const a = weekStartOf(label)
  if (!a) return null
  const b = new Date(a)
  b.setDate(a.getDate() + 6)
  return `${a.getMonth() === b.getMonth() ? fmtDay(a, false) : fmtDay(a, true)}–${fmtDay(b, true)}`
}

// Every chart whose x labels are weeks (W47, ...) gets the dates on a grey line under them (KRCS 30 Nov 2026), with
// no change to each chart: category axes make room for a second line, and this plugin writes the dates there in grey.
const isWeeks = (labels) => Array.isArray(labels) && labels.length > 0 && labels.every((l) => WEEK.test(String(l).trim()))
const DATE_LINE = '\u2007'   // an invisible second line that keeps the room for the date

ChartJS.defaults.scales.category.ticks.callback = function weekTick(value) {
  const label = this.getLabelForValue(value)
  return this.axis === 'x' && !this.chart.options.indexAxis?.startsWith?.('y') && isWeeks(this.chart.data.labels) ? [label, DATE_LINE] : label
}

ChartJS.register({
  id: 'weekDates',
  afterDraw(chart) {
    const scale = chart.scales.x
    if (!scale || scale.type !== 'category' || chart.options.indexAxis === 'y' || !isWeeks(chart.data.labels)) return
    const items = scale.getLabelItems?.(chart.chartArea) || []
    const { ctx } = chart
    ctx.save()
    for (const item of items) {
      const lines = Array.isArray(item.label) ? item.label : [item.label]
      if (lines[1] !== DATE_LINE || item.options.rotation) continue
      const dates = weekDates(lines[0])
      if (!dates) continue
      const font = item.font || { size: 11, lineHeight: 13, string: '11px sans-serif' }
      const size = Math.max(9, (font.size || 11) - 1)
      ctx.font = `${size}px ${CHART_FONT.family}`
      ctx.fillStyle = '#6B7280'
      ctx.textAlign = 'center'
      ctx.textBaseline = item.options.textBaseline || 'middle'
      const [x, y] = item.options.translation
      ctx.fillText(dates, x, y + (item.textOffset || 0) + (font.lineHeight || size * 1.2))
    }
    ctx.restore()
  },
})
