import { useUiStore, type UiColorMode, type UiColorPalette } from '../store/useUiStore'

const palettes: Array<{ id: UiColorPalette; label: string; colors: [string, string] }> = [
  { id: 'ocean', label: 'Ocean', colors: ['#3b8275', '#83c8b3'] },
  { id: 'forest', label: 'Forest', colors: ['#317153', '#66bd93'] },
  { id: 'violet', label: 'Violet', colors: ['#7651b5', '#b6a1e5'] },
]

const colorModes: Array<{ id: UiColorMode; label: string }> = [
  { id: 'dark', label: 'Dark' },
  { id: 'light', label: 'Light' },
]

export function ThemeCustomizer() {
  const colorPalette = useUiStore((state) => state.colorPalette)
  const colorMode = useUiStore((state) => state.colorMode)
  const setColorPalette = useUiStore((state) => state.setColorPalette)
  const setColorMode = useUiStore((state) => state.setColorMode)

  return (
    <section className="theme-customizer" aria-label="Workspace appearance">
      <div className="theme-customizer-heading">
        <div>
          <strong>Workspace appearance</strong>
          <small>Choose a color palette and display mode.</small>
        </div>
        <div className="theme-mode-options" role="group" aria-label="Display mode">
          {colorModes.map((mode) => (
            <button
              key={mode.id}
              type="button"
              aria-pressed={colorMode === mode.id}
              className={colorMode === mode.id ? 'selected' : ''}
              onClick={() => setColorMode(mode.id)}
            >
              {mode.label}
            </button>
          ))}
        </div>
      </div>
      <div className="theme-palette-options" role="group" aria-label="Color palette">
        {palettes.map((palette) => (
          <button
            key={palette.id}
            type="button"
            aria-pressed={colorPalette === palette.id}
            className={colorPalette === palette.id ? 'selected' : ''}
            onClick={() => setColorPalette(palette.id)}
          >
            <span
              className="theme-palette-swatch"
              aria-hidden="true"
              style={{ background: `linear-gradient(135deg, ${palette.colors[0]}, ${palette.colors[1]})` }}
            />
            {palette.label}
          </button>
        ))}
      </div>
    </section>
  )
}
