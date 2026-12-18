'use strict';
// Light / dark theme for the browse pages (Bootstrap: data-bs-theme) and the data-entry admin
// (Django: data-theme). Follows the computer's setting until the sun/moon button is clicked;
// the choice is then kept in the admin's own localStorage key, so it covers both.
// Loaded in <head> without defer, so the page never flashes in the wrong theme.
(function () {
  const darkQuery = window.matchMedia('(prefers-color-scheme: dark)');
  const root = document.documentElement;

  function current() {
    const mode = localStorage.getItem('theme');
    if (mode === 'light' || mode === 'dark') return mode;
    return darkQuery.matches ? 'dark' : 'light';  // no choice yet (or the admin's old "auto")
  }

  function apply(mode) {
    root.dataset.theme = mode;
    root.dataset.bsTheme = mode;
  }

  function toggle() {
    const next = current() === 'dark' ? 'light' : 'dark';
    localStorage.setItem('theme', next);
    apply(next);
  }

  apply(current());
  darkQuery.addEventListener('change', () => apply(current()));
  document.addEventListener('click', event => {
    if (event.target.closest && event.target.closest('.nk-theme-toggle')) toggle();
  });
})();
