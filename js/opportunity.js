document.addEventListener('DOMContentLoaded', async () => {
  const container = document.getElementById('detail-container');
  const params = new URLSearchParams(window.location.search);
  const oppId = (params.get('id') || '').trim();

  const escapeHtml = window.escapeHtml || function(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;')
      .replace(/`/g, '&#96;');
  };
  const cleanUrl = window.sanitizeHttpUrl || (u => u);

  function resolveLink(opp) {
    let displayLink = cleanUrl(opp.link) || cleanUrl(opp.source_url) || '';
    try {
      if (displayLink) {
        const u = new URL(displayLink);
        const fallbackSource = cleanUrl(opp.source_url);
        if ((u.pathname === '/' || u.pathname === '') && !u.search && fallbackSource) {
          displayLink = fallbackSource;
        }
      }
    } catch (e) {}
    return displayLink;
  }

  if (!oppId) {
    container.innerHTML = '<h2>Opportunity not specified</h2><p>Return to the <a href="portal.html">portal</a> to browse all listings.</p>';
    return;
  }

  let opp = null;
  if (window.supabaseClient) {
    try {
      const { data, error } = await window.supabaseClient
        .from('opportunities')
        .select('id,category,title,organization,deadline,description,link,source_url')
        .eq('id', oppId)
        .eq('status', 'approved')
        .limit(1);
      if (!error && data && data.length > 0) {
        opp = data[0];
      }
    } catch (e) {
      console.warn('Supabase detail fetch failed, falling back:', e);
    }
  }

  if (!opp && typeof window.getOpportunities === 'function') {
    const all = await window.getOpportunities();
    opp = all.find(o => o.id === oppId) || null;
  }

  if (!opp) {
    container.innerHTML = '<h2>Opportunity not found or no longer active</h2><p>Please check the <a href="portal.html">Ekayan Info Portal</a> for current opportunities.</p>';
    return;
  }

  const today = new Date().toISOString().split('T')[0];
  let deadlineText = 'No fixed deadline';
  let deadlineClass = '';
  if (opp.deadline) {
    const diffDays = Math.ceil((new Date(opp.deadline) - new Date(today)) / (1000 * 60 * 60 * 24));
    if (diffDays < 0) {
      deadlineText = 'Expired';
      deadlineClass = 'expired';
    } else if (diffDays === 0) {
      deadlineText = '⚠️ Closes Today!';
      deadlineClass = 'closing-soon';
    } else if (diffDays <= 3) {
      deadlineText = `⚠️ Closing in ${diffDays} day${diffDays > 1 ? 's' : ''}!`;
      deadlineClass = 'closing-soon';
    } else if (diffDays <= 7) {
      deadlineText = `📅 Closes in ${diffDays} days`;
      deadlineClass = 'closes-warning';
    } else {
      deadlineText = `📅 Closes: ${new Date(opp.deadline).toLocaleDateString('en-GB')}`;
      deadlineClass = 'normal';
    }
  }

  const applyLink = resolveLink(opp);
  document.title = `${opp.title} | Ekayan Info Portal`;

  container.innerHTML = `
    <div class="card-header">
      <span class="card-category">${escapeHtml(opp.category || 'Opportunity')}</span>
      <span class="card-deadline ${deadlineClass}">${escapeHtml(deadlineText)}</span>
    </div>
    <h1 class="detail-title">${escapeHtml(opp.title)}</h1>
    <div class="detail-org">🏢 ${escapeHtml(opp.organization || 'Organization N/A')}</div>
    <div class="detail-body">${escapeHtml(opp.description || 'Details will be updated soon.')}</div>
    <div class="detail-disclaimer">
      <strong>🔴 DISCLAIMER:</strong> Shared for information only. Please verify eligibility, deadline, fees, and other details on the official provider website before applying. Ekayan does not guarantee the accuracy or outcome of this opportunity.
    </div>
    <div class="detail-actions">
      <a href="portal.html" class="back-link" style="margin-bottom:0;">← All Opportunities</a>
      ${applyLink && applyLink !== '#' ? `<a href="${escapeHtml(applyLink)}" target="_blank" rel="noopener noreferrer" class="btn btn-primary">Apply on Official / Source Site →</a>` : ''}
    </div>
  `;
});
