/**
 * Shared topbar authentication hydration + toast notifications for TryOn Fitz.
 */
window.FitzAuth = { user: null, ready: null };

window.fitzToast = function fitzToast(message, type = 'info') {
  let host = document.getElementById('fitz-toast-host');
  if (!host) {
    host = document.createElement('div');
    host.id = 'fitz-toast-host';
    host.className = 'toast-host';
    document.body.append(host);
  }
  const toast = document.createElement('div');
  toast.className = 'toast toast-' + type;
  toast.setAttribute('role', 'status');
  toast.textContent = message;
  host.append(toast);
  requestAnimationFrame(() => toast.classList.add('show'));
  setTimeout(() => {
    toast.classList.remove('show');
    setTimeout(() => toast.remove(), 220);
  }, 3600);
};

async function refreshNav() {
  try {
    const response = await fetch('/api/me');
    const data = await response.json();
    const user = data.user || null;
    window.FitzAuth.user = user;

    const account = document.getElementById('account-link');
    const logout = document.getElementById('logout-btn');
    const seller = document.getElementById('seller-link');
    const admin = document.getElementById('admin-link');
    const badge = document.getElementById('nav-user-badge');

    if (seller) seller.hidden = !(user && (user.role === 'seller' || user.role === 'admin'));
    if (admin) admin.hidden = !(user && user.role === 'admin');
    if (account) account.hidden = Boolean(user);
    if (logout) logout.hidden = !user;
    if (badge) {
      badge.hidden = !user;
      if (user) {
        const roleLabel = user.role === 'admin' ? 'ADMIN' : user.role === 'seller' ? (user.brand_name || 'SELLER') : 'SHOPPER';
        badge.textContent = roleLabel;
        badge.title = user.email;
        badge.dataset.role = user.role;
      }
    }
    return user;
  } catch (_) {
    return null;
  }
}

document.getElementById('logout-btn')?.addEventListener('click', async () => {
  await fetch('/api/logout', { method: 'POST' });
  location.href = '/account.html';
});

window.FitzAuth.ready = refreshNav();
