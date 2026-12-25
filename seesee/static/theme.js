// Loaded synchronously in <head> so the page never flashes the wrong colors.
(function () {
    var root = document.documentElement, mode = localStorage.getItem('theme');
    var dark = mode ? mode === 'dark' : window.matchMedia('(prefers-color-scheme: dark)').matches;
    root.classList.toggle('dark', dark);
    root.dataset.theme = localStorage.getItem('seesee-theme') || 'mint';
})();
