import { useEffect } from 'react'
import { useUiStore } from '../store/useUiStore'

export function ThemePreferencesSync() {
  const colorPalette = useUiStore((state) => state.colorPalette)
  const colorMode = useUiStore((state) => state.colorMode)

  useEffect(() => {
    document.documentElement.dataset.colorPalette = colorPalette
    document.documentElement.dataset.colorMode = colorMode
  }, [colorMode, colorPalette])

  return null
}
