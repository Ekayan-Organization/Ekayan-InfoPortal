// js/review.js
// Admin Approval Queue Controller supporting Supabase + LocalStorage fallback

// Page routing switcher
window.switchAdminTab = function(tab) {
  document.getElementById('section-manage').style.display = tab === 'manage' ? '' : 'none';
  document.getElementById('section-review').style.display = tab === 'review' ? '' : 'none';
  document.getElementById('tab-manage').classList.toggle('active', tab === 'manage');
  document.getElementById('tab-review').classList.toggle('active', tab === 'review');
};

// ─────────────────────────────────────────────
// Pending data helpers
// ─────────────────────────────────────────────
async function getPending() {
  if (window.USE_SUPABASE) {
    try {
      const headers = window.getAdminAuthHeaders ? window.getAdminAuthHeaders() : {};
      const res = await fetch(window.apiUrl ? window.apiUrl('/pending-opportunities') : '/pending-opportunities', { headers });
      if (res.ok) {
        const data = await res.json();
        if (data && data.success && Array.isArray(data.items)) {
          return data.items;
        }
      }
      console.warn("Server pending fetch failed:", res.status);
      return [];
    } catch (e) {
      console.warn("Server pending fetch connection failed:", e);
      return [];
    }
  }
  return JSON.parse(localStorage.getItem('ekayan_pending') || '[]');
}

function savePendingLocal(data) {
  localStorage.setItem('ekayan_pending', JSON.stringify(data));
}

function updateBadge(count) {
  document.getElementById('pending-badge').textContent = count;
}

// ─────────────────────────────────────────────
// Render Review Queue
// ─────────────────────────────────────────────
async function renderReviewQueue() {
  const container = document.getElementById('review-queue-container');
  let items = [];
  try {
    items = await getPending();
  } catch (e) {
    console.error("Error reading pending queue:", e);
  }
  
  // Filter for local storage items that are pending
  if (!window.supabaseClient) {
    items = items.filter(i => i.status === 'pending');
  }
  updateBadge(items.length);

  if (items.length === 0) {
    container.innerHTML = `
      <div class="empty-state">
        <p style="font-size:1.1rem;">✅ No items pending review.</p>
        <p style="margin-top:0.5rem; font-size:0.85rem;">
          Run <code style="background:rgba(255,255,255,0.1);padding:2px 6px;border-radius:4px;">python scraper.py</code> after adding source URLs to fetch new opportunities.
        </p>
      </div>`;
    return;
  }

  container.innerHTML = '';

  const esc = window.escapeHtml || (s => String(s || ''));
  const cleanUrl = window.sanitizeHttpUrl || (u => u);

  items.forEach(item => {
    const card = document.createElement('div');
    card.className = 'card';
    card.style.marginBottom = '1rem';

    const deadline = item.deadline
      ? new Date(item.deadline).toLocaleDateString('en-GB')
      : 'Not specified';
    const safeSourceUrl = cleanUrl(item.source_url);
    const sourceHtml = safeSourceUrl
      ? `<a href="${esc(safeSourceUrl)}" target="_blank" rel="noopener noreferrer" style="color:var(--primary-color);">${esc(safeSourceUrl)}</a>`
      : `<span>${esc(item.source_url || 'N/A')}</span>`;

    const verifyBadge = item.needs_review
      ? ' <span style="background:rgba(255,159,67,0.2);color:#ff9f43;border:1px solid rgba(255,159,67,0.4);border-radius:6px;padding:2px 8px;font-size:0.75rem;vertical-align:middle;">⚠️ Verify Link</span>'
      : '';

    card.innerHTML = `
      <div class="card-header">
        <span class="card-category">${esc(item.category || 'unknown')}</span>
        <span class="card-deadline">📅 ${esc(deadline)}</span>
      </div>
      <h3 class="card-title" style="margin-bottom:0.3rem;">${esc(item.title || '')}${verifyBadge}</h3>
      <div class="card-org">${esc(item.organization || 'Unknown org')}</div>
      <p class="card-desc">${esc(item.description || '')}</p>
      <div style="font-size:0.8rem; color:var(--text-muted); margin-bottom:1rem;">
        🔗 Source: ${sourceHtml}
        &nbsp;|&nbsp; Found on: ${esc(item.ai_found_on || 'N/A')}
      </div>
      <div class="card-footer" style="gap:10px;">
        <button class="btn btn-primary btn-approve" data-id="${esc(item.id || '')}" style="flex:1;">✅ Approve — Publish Live</button>
        <button class="btn btn-danger btn-reject" data-id="${esc(item.id || '')}" style="flex:1;">❌ Reject</button>
      </div>
    `;

    container.appendChild(card);
  });

  // Attach approve/reject handlers
  document.querySelectorAll('.btn-approve').forEach(btn => {
    btn.addEventListener('click', (e) => handleApprove(e.target.closest('button').dataset.id));
  });
  document.querySelectorAll('.btn-reject').forEach(btn => {
    btn.addEventListener('click', (e) => handleReject(e.target.closest('button').dataset.id));
  });
}

// ─────────────────────────────────────────────
// Helper to resolve the best link, avoiding generic root homepages
function getEffectiveLink(link, source) {
  if (!link) return source || '';
  try {
    const u = new URL(link.trim());
    if ((u.pathname === '/' || u.pathname === '') && !u.search && source) {
      return source.trim();
    }
  } catch (e) {}
  return link.trim();
}

// Approve: move from pending → live opportunities via authenticated Flask endpoint
// ─────────────────────────────────────────────
async function handleApprove(id) {
  if (window.USE_SUPABASE) {
    try {
      const pendingItems = await getPending();
      const target = pendingItems.find(i => i.id === id);
      const resolvedLink = target ? getEffectiveLink(target.link, target.source_url) : undefined;

      const authHeaders = window.getAdminAuthHeaders
        ? window.getAdminAuthHeaders({ 'Content-Type': 'application/json' })
        : { 'Content-Type': 'application/json' };
      const res = await fetch(window.apiUrl ? window.apiUrl('/approve-opportunity') : '/approve-opportunity', {
        method: 'POST',
        headers: authHeaders,
        body: JSON.stringify({ id, link: resolvedLink })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.success) {
        alert(`⚠️ Approval failed: ${data.error || 'Server error'}`);
        return;
      }

      const item = data.opportunity || target || { title: id };
      await renderReviewQueue();
      if (typeof renderTable === 'function') await renderTable();

      if (data.already_approved) {
        alert(`ℹ️ "${item.title}" was already approved.`);
        return;
      }

      const sentChannels = [];
      if (data.whatsapp_sent) sentChannels.push('WhatsApp group');
      if (data.telegram_sent) sentChannels.push('Telegram channel');

      if (sentChannels.length > 0) {
        alert(`✅ "${item.title}" is now live!\n\n📲 Notification sent to: ${sentChannels.join(' & ')}!`);
      } else {
        alert(`✅ "${item.title}" is now live on the public portal!\n\n(WhatsApp & Telegram notifications not yet configured)`);
      }
    } catch (err) {
      alert(`⚠️ Could not reach server to approve opportunity: ${err.message}`);
    }
    return;
  }

  // LocalStorage fallback (when USE_SUPABASE is false)
  let item = null;
  let pending = JSON.parse(localStorage.getItem('ekayan_pending') || '[]');
  const idx = pending.findIndex(i => i.id === id);
  if (idx !== -1) {
    pending[idx].status = 'approved';
    item = pending[idx];
    savePendingLocal(pending);

    let live = JSON.parse(localStorage.getItem('ekayan_opportunities') || '[]');
    live.push({
      id: item.id,
      category: item.category,
      title: item.title,
      organization: item.organization,
      deadline: item.deadline,
      description: item.description,
      link: getEffectiveLink(item.link, item.source_url)
    });
    localStorage.setItem('ekayan_opportunities', JSON.stringify(live));
  }

  await renderReviewQueue();
  if (typeof renderTable === 'function') await renderTable();
  if (item) {
    alert(`✅ "${item.title}" is now live on the public portal!`);
  }
}

// ─────────────────────────────────────────────
// Reject: mark as rejected (stays hidden)
// ─────────────────────────────────────────────
async function handleReject(id) {
  if (!confirm('Reject this opportunity? It will be removed from the queue.')) return;

  if (window.USE_SUPABASE) {
    try {
      const authHeaders = window.getAdminAuthHeaders
        ? window.getAdminAuthHeaders({ 'Content-Type': 'application/json' })
        : { 'Content-Type': 'application/json' };
      const res = await fetch(window.apiUrl ? window.apiUrl('/reject-opportunity') : '/reject-opportunity', {
        method: 'POST',
        headers: authHeaders,
        body: JSON.stringify({ id })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.success) {
        alert(`⚠️ Reject failed: ${data.error || 'Server error'}`);
        return;
      }
      await renderReviewQueue();
      return;
    } catch (e) {
      alert(`⚠️ Could not reach server to reject opportunity: ${e.message}`);
      return;
    }
  }

  // Local fallback
  let pending = JSON.parse(localStorage.getItem('ekayan_pending') || '[]');
  const idx = pending.findIndex(i => i.id === id);
  if (idx !== -1) {
    pending[idx].status = 'rejected';
    savePendingLocal(pending);
  }
  await renderReviewQueue();
}

// ─────────────────────────────────────────────
// Auto-sync with pending.json
// ─────────────────────────────────────────────
async function syncPendingWithFile() {
  try {
    const res = await fetch('./pending.json');
    if (!res.ok) return;
    const fileItems = await res.json();
    if (!Array.isArray(fileItems) || fileItems.length === 0) return;

    if (window.USE_SUPABASE) {
      const authHeaders = window.getAdminAuthHeaders
        ? window.getAdminAuthHeaders({ 'Content-Type': 'application/json' })
        : { 'Content-Type': 'application/json' };
      if (!authHeaders['Authorization']) return;
      await fetch(window.apiUrl ? window.apiUrl('/sync-pending') : '/sync-pending', {
        method: 'POST',
        headers: authHeaders,
        body: JSON.stringify({ items: fileItems })
      });
    } else {
      // Local fallback
      let pending = JSON.parse(localStorage.getItem('ekayan_pending') || '[]');
      let updated = false;
      fileItems.forEach(fileItem => {
        if (!pending.some(i => i.id === fileItem.id)) {
          if (!fileItem.status) fileItem.status = 'pending';
          pending.push(fileItem);
          updated = true;
        }
      });
      if (updated) {
        savePendingLocal(pending);
      }
    }
  } catch (e) {
    console.log('Skipping auto-sync from pending.json (running on file:// protocol or CORS restriction).');
  }
}

// Initial render
document.addEventListener('DOMContentLoaded', async () => {
  await syncPendingWithFile();
  renderReviewQueue();
  
  // Attach run-scraper listener
  const btn = document.getElementById('btn-run-scraper');
  if (btn) {
    btn.addEventListener('click', async () => {
      const originalText = btn.textContent;
      btn.disabled = true;
      btn.textContent = '⏳ Running Scraper...';
      
      try {
        const authHeaders = window.getAdminAuthHeaders ? window.getAdminAuthHeaders() : {};
        const res = await fetch(window.apiUrl ? window.apiUrl('/run-scraper') : '/run-scraper', {
          method: 'POST',
          headers: authHeaders
        });
        const data = await res.json();
        
        if (res.ok && data.success) {
          alert('🎉 Scraper completed successfully! Reloading queue...');
          await syncPendingWithFile();
          renderReviewQueue();
        } else {
          console.error('Scraper failed:', data);
          alert('⚠ Scraper run failed:\n' + (data.stderr || data.error || 'Check dev server terminal logs.'));
        }
      } catch (err) {
        console.error('Network error triggering scraper:', err);
        alert('⚠ Could not connect to dev server.\nMake sure you started "python server.py" in your terminal instead of a standard browser file view.');
      } finally {
        btn.disabled = false;
        btn.textContent = originalText;
      }
    });
  }
});
