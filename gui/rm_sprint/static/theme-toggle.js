(() => {
  'use strict'
  const STORAGE_KEY = 'rmsprint-theme'
  const button = document.getElementById('themeMenuButton')
  const icon = button ? button.querySelector('.theme-icon') : null
  const items = document.querySelectorAll('[data-theme-value]')
  const icons = {
    light: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"><circle cx="8" cy="8" r="3.3" fill="currentColor" stroke="none"/><line x1="8" y1="0.6" x2="8" y2="2.3"/><line x1="8" y1="13.7" x2="8" y2="15.4"/><line x1="0.6" y1="8" x2="2.3" y2="8"/><line x1="13.7" y1="8" x2="15.4" y2="8"/><line x1="2.7" y1="2.7" x2="3.9" y2="3.9"/><line x1="12.1" y1="12.1" x2="13.3" y2="13.3"/><line x1="2.7" y1="13.3" x2="3.9" y2="12.1"/><line x1="12.1" y1="3.9" x2="13.3" y2="2.7"/></svg>',
    dark: '<svg width="16" height="16" viewBox="0 0 16 16"><mask id="themeMoonMaskButton"><rect width="16" height="16" fill="#fff"/><circle cx="10.3" cy="6" r="5.2" fill="#000"/></mask><circle cx="8" cy="8" r="6.4" fill="currentColor" mask="url(#themeMoonMaskButton)"/></svg>',
    auto: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"><rect x="1.5" y="2.5" width="13" height="8.5" rx="1"/><line x1="5.5" y1="14" x2="10.5" y2="14"/><line x1="8" y1="11" x2="8" y2="14"/></svg>',
  }

  const getStoredMode = () => localStorage.getItem(STORAGE_KEY) || 'auto'
  const systemPrefersDark = () => window.matchMedia('(prefers-color-scheme: dark)').matches

  const applyEffectiveTheme = mode => {
    const effective = mode === 'auto' ? (systemPrefersDark() ? 'dark' : 'light') : mode
    document.documentElement.setAttribute('data-bs-theme', effective)
  }

  const updateUI = mode => {
    if (icon) icon.innerHTML = icons[mode] || icons.auto
    items.forEach(item => {
      item.classList.toggle('active', item.dataset.themeValue === mode)
    })
  }

  const setMode = mode => {
    localStorage.setItem(STORAGE_KEY, mode)
    applyEffectiveTheme(mode)
    updateUI(mode)
  }

  const initialMode = getStoredMode()
  applyEffectiveTheme(initialMode)
  updateUI(initialMode)

  items.forEach(item => {
    item.addEventListener('click', () => setMode(item.dataset.themeValue))
  })

  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
    if (getStoredMode() === 'auto') applyEffectiveTheme('auto')
  })
})()
