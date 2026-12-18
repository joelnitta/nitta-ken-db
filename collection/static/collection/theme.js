'use strict';
// Light / dark / auto theme for the browse pages (Bootstrap: data-bs-theme) and the data-entry
// admin (Django: data-theme). Uses the admin's own localStorage key, so one choice covers both.
// Loaded in <head> without defer, so the page never flashes in the wrong theme.
(function () {
  const MODES = ['auto', 'light', 'dark'];
  const darkQuery = window.matchMedia('(prefers-color-scheme: dark)');
  const root = document.documentElement;

  function stored() {
    const mode = localStorage.getItem('theme');
    return MODES.includes(mode) ? mode : 'auto';
  }

  function apply(mode) {
    root.dataset.theme = mode;
    root.dataset.bsTheme = mode === 'auto' ? (darkQuery.matches ? 'dark' : 'light') : mode;
  }

  function cycle() {
    // Auto -> the opposite of what auto shows -> the same as auto -> auto (as the Django admin does).
    const mode = stored();
    const autoDark = darkQuery.matches;
    const next = mode === 'auto' ? (autoDark ? 'light' : 'dark')
      : mode === (autoDark ? 'light' : 'dark') ? (autoDark ? 'dark' : 'light') : 'auto';
    localStorage.setItem('theme', next);
    apply(next);
  }

  apply(stored());
  darkQuery.addEventListener('change', () => apply(stored()));
  document.addEventListener('click', event => {
    if (event.target.closest && event.target.closest('.nk-theme-toggle')) cycle();
  });
})();
