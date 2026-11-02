import { MTF_TIPS, mtfTipId, type MtfTipKey } from '../utils/mtfTimeframes'

// Shown on hover or keyboard focus of the parent `.mtf-has-tip` element.
export function MtfTip({ tip }: { tip: MtfTipKey }) {
  const info = MTF_TIPS[tip]
  return (
    <span className="mtf-tip" role="tooltip" id={mtfTipId(tip)}>
      <strong>{info.title}</strong>
      <span>{info.what}</span>
      {info.up && <span className="mtf-tip-up"><b>Increase ↑</b> {info.up}</span>}
      {info.down && <span className="mtf-tip-down"><b>Decrease ↓</b> {info.down}</span>}
    </span>
  )
}
