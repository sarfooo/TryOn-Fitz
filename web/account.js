/**
 * TryOn Fitz — Account login & shopper/seller signup controller.
 */
const nextParam = new URLSearchParams(location.search).get('next');
const ALLOWED_NEXT_PATHS = new Set(['/', '/index.html', '/seller.html', '/admin.html', '/tryon.html', '/wardrobe.html']);

function safeNextUrl() {
  if (!nextParam || nextParam.includes('\\')) return null;
  try {
    const parsed = new URL(nextParam, location.origin);
    if (parsed.origin !== location.origin) return null;
    if (!ALLOWED_NEXT_PATHS.has(parsed.pathname)) return null;
    return parsed.pathname + parsed.search;
  } catch (_) {
    return null;
  }
}

function defaultDestination(user) {
  const safe = safeNextUrl();
  if (safe) return safe;
  if (user?.role === 'admin') return '/admin.html';
  if (user?.role === 'seller') return '/seller.html';
  return '/';
}

async function submitAccount(event, route, errorId) {
  event.preventDefault();
  const form = event.currentTarget;
  const error = document.getElementById(errorId);
  error.textContent = '';
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    const body = Object.fromEntries(new FormData(form));
    const response = await fetch(route, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw Error(data.error || 'Please try again.');
    location.href = defaultDestination(data.user);
  } catch (failure) {
    error.textContent = failure.message;
    button.disabled = false;
  }
}

document.getElementById('login-form').addEventListener('submit', (e) => submitAccount(e, '/api/login', 'login-error'));
document.getElementById('signup-form').addEventListener('submit', (e) => submitAccount(e, '/api/signup', 'signup-error'));

document.querySelectorAll('.demo-fill').forEach((btn) => {
  btn.addEventListener('click', () => {
    document.getElementById('login-email').value = btn.dataset.email;
    document.getElementById('login-password').value = btn.dataset.pass;
    document.getElementById('login-error').textContent = '';
    if (window.fitzToast) window.fitzToast(`Filled ${btn.textContent} credentials`, 'info');
  });
});

document.querySelectorAll('input[name="role"]').forEach((radio) => {
  radio.addEventListener('change', () => {
    const isSeller = radio.value === 'seller' && radio.checked;
    document.getElementById('signup-brand-wrap').hidden = !isSeller;
    document.getElementById('signup-brand-input').required = isSeller;
    document.getElementById('role-opt-shopper').classList.toggle('selected', !isSeller);
    document.getElementById('role-opt-seller').classList.toggle('selected', isSeller);
  });
});

if (nextParam === '/seller.html') {
  document.getElementById('login-context-note').textContent = 'Seller Studio requires a Brand Seller or Platform Admin account.';
} else if (nextParam === '/admin.html') {
  document.getElementById('login-context-note').textContent = 'Admin Panel requires a Platform Admin account.';
}

fetch('/api/config').then((r) => r.json()).then((cfg) => {
  if (cfg.demo_mode === false) {
    const strip = document.querySelector('.demo-strip');
    if (strip) strip.hidden = true;
  }
}).catch(() => {});

if (window.FitzAuth && window.FitzAuth.ready) {
  window.FitzAuth.ready.then((user) => {
    const banner = document.getElementById('active-session-banner');
    if (!user || !banner) return;
    banner.hidden = false;
    const roleLabel = user.role === 'admin' ? 'Platform Admin' : user.role === 'seller' ? (user.brand_name || 'Brand Seller') : 'Shopper';
    document.getElementById('session-banner-title').textContent = `Signed in as ${user.email} (${roleLabel})`;
    document.getElementById('session-banner-sub').textContent = 'Continue to your workspace or sign in below to switch accounts.';
    const actions = document.getElementById('session-banner-actions');
    actions.replaceChildren();
    const links = [['My Wardrobe →', '/wardrobe.html']];
    if (user.role === 'seller' || user.role === 'admin') links.unshift(['Seller Studio →', '/seller.html']);
    if (user.role === 'admin') links.unshift(['Admin Panel →', '/admin.html']);
    links.forEach(([label, href], idx) => {
      const a = document.createElement('a');
      a.className = idx === 0 ? 'btn-primary btn-sm' : 'btn-outline btn-sm';
      a.href = href;
      a.textContent = label;
      actions.append(a);
    });
    const outBtn = document.createElement('button');
    outBtn.type = 'button';
    outBtn.className = 'btn-ghost btn-sm';
    outBtn.textContent = 'Log out';
    outBtn.addEventListener('click', async () => {
      await fetch('/api/logout', { method: 'POST' });
      location.reload();
    });
    actions.append(outBtn);
  });
}
