(() => {
  const nav = document.querySelector('.site-header nav');
  if (!nav) return;
  const trigger = document.createElement('button');
  trigger.type = 'button';
  trigger.className = 'nav-menu-toggle';
  trigger.textContent = 'Меню';
  nav.id = 'page-navigation';
  trigger.setAttribute('aria-controls', nav.id);
  const small = matchMedia("(max-width:730px)");
  function setOpen(open) {
    nav.inert = small.matches && !open;
    nav.dataset.open = String(open);
    trigger.setAttribute('aria-expanded', String(open));
  }
  setOpen(false);
  small.addEventListener("change", () => setOpen(false));
  nav.before(trigger);
  trigger.addEventListener('click', () => setOpen(nav.dataset.open !== 'true'));
  nav.addEventListener('click', () => setOpen(false));
  document.addEventListener('click', event => {
    if (!event.target.closest('.site-header')) setOpen(false);
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && nav.dataset.open === 'true') {
      setOpen(false);
      trigger.focus();
    }
  });

  // Подсветка активного раздела в шапке при скролле
  const navLinks = Array.from(nav.querySelectorAll('a'));
  const sectionLinks = navLinks
    .map(a => {
      const href = a.getAttribute('href') || '';
      if (!href.startsWith('#')) return null;
      return { link: a, id: href.slice(1) };
    })
    .filter(Boolean);

  if (sectionLinks.length > 0) {
    const updateActive = () => {
      const scrollY = window.scrollY + 140;
      let currentId = null;
      for (const item of sectionLinks) {
        const el = document.getElementById(item.id);
        if (el && el.offsetTop <= scrollY) {
          currentId = item.id;
        }
      }
      for (const item of sectionLinks) {
        const active = item.id === currentId;
        item.link.classList.toggle('is-active', active);
        if (active) item.link.setAttribute('aria-current', 'location');
        else item.link.removeAttribute('aria-current');
      }
    };
    window.addEventListener('scroll', updateActive, { passive: true });
    window.addEventListener('load', updateActive);
    setTimeout(updateActive, 200);
  }
})();
