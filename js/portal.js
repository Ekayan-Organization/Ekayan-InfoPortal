document.addEventListener('DOMContentLoaded', () => {
  const grid = document.getElementById('opportunities-grid');
  const searchInput = document.getElementById('search-input');
  const tabs = document.querySelectorAll('.tab-btn');
  
  let currentCategory = 'all';
  let searchQuery = '';

  async function renderGrid() {
    grid.innerHTML = '';
    const allOpps = await window.getOpportunities();
    const today = new Date().toISOString().split('T')[0];
    
    // Filter out expired, and apply category/search filters
    const filtered = allOpps.filter(opp => {
      // Expiry Logic
      if (opp.deadline && opp.deadline < today) return false; 
      
      // Category filter
      if (currentCategory !== 'all' && opp.category !== currentCategory) return false;
      
      // Search filter
      if (searchQuery) {
        const query = searchQuery.toLowerCase();
        const matchesTitle = opp.title.toLowerCase().includes(query);
        const matchesOrg = opp.organization.toLowerCase().includes(query);
        const matchesDesc = opp.description.toLowerCase().includes(query);
        if (!matchesTitle && !matchesOrg && !matchesDesc) return false;
      }
      
      return true;
    });

    const localKws = ['pune', 'mumbai', 'maharashtra', 'mht-cet', 'mht cet', 'mahadbt', 'mahasarathi', 'nagpur', 'nashik'];
    const isLocalPriority = (opp) => {
      const text = `${opp.title || ''} ${opp.organization || ''} ${opp.link || ''} ${opp.description || ''}`.toLowerCase();
      return localKws.some(kw => text.includes(kw));
    };
    filtered.sort((a, b) => {
      const localDiff = (isLocalPriority(b) ? 1 : 0) - (isLocalPriority(a) ? 1 : 0);
      if (localDiff !== 0) return localDiff;
      return String(b.ai_found_on || b.created_at || '').localeCompare(String(a.ai_found_on || a.created_at || ''));
    });

    if (filtered.length === 0) {
      grid.innerHTML = `
        <div style="grid-column: 1/-1; text-align:center; padding: 3rem; color: var(--text-secondary);">
          <h3>No opportunities found</h3>
          <p>Try adjusting your search or filters.</p>
        </div>
      `;
      return;
    }

    filtered.forEach(opp => {
      // Calculate days left
      let deadlineText = 'No deadline';
      let deadlineClass = '';
      if (opp.deadline) {
        const d1 = new Date(today);
        const d2 = new Date(opp.deadline);
        const diffTime = d2 - d1;
        const diffDays = Math.ceil(diffTime / (1000 * 60 * 60 * 24));
        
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

      // Resolve link to source_url fallback if it's a generic root URL
      const esc = window.escapeHtml || (s => String(s || ''));
      const cleanUrl = window.sanitizeHttpUrl || (u => u);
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

      // Get source name from URL
      let sourceName = 'Official Website';
      try {
        if (displayLink) {
          const u = new URL(displayLink);
          let host = u.hostname.replace('www.', '');
          if (host.includes('buddy4study.com')) sourceName = 'Buddy4Study';
          else if (host.includes('shiksha.com')) sourceName = 'Shiksha';
          else if (host.includes('careers360.com')) sourceName = 'Careers360';
          else sourceName = host;
        }
      } catch (e) {}

      const rawDesc = opp.description || '';
      const shortDesc = rawDesc.length > 200 ? `${rawDesc.slice(0, 197)}...` : rawDesc;
      const detailUrl = `opportunity.html?id=${encodeURIComponent(opp.id || '')}`;

      const card = document.createElement('div');
      card.className = 'card';
      card.innerHTML = `
        <div class="card-header">
          <span class="card-category">${esc(opp.category || '')}</span>
          <span class="card-deadline ${esc(deadlineClass)}">
            ${esc(deadlineText)}
          </span>
        </div>
        <h3 class="card-title">${esc(opp.title || '')}</h3>
        <div class="card-org">${esc(opp.organization || '')}</div>
        <p class="card-desc">${esc(shortDesc)}</p>
        <div class="card-footer">
          <span class="card-source" title="${esc(displayLink)}">Source: ${esc(sourceName)}</span>
          <a href="${esc(detailUrl)}" class="btn btn-primary">View Details →</a>
        </div>
      `;
      grid.appendChild(card);
    });
  }

  // Event Listeners for Tabs
  tabs.forEach(tab => {
    tab.addEventListener('click', (e) => {
      tabs.forEach(t => t.classList.remove('active'));
      e.target.classList.add('active');
      currentCategory = e.target.dataset.category;
      renderGrid();
    });
  });

  // Event Listener for Search
  searchInput.addEventListener('input', (e) => {
    searchQuery = e.target.value;
    renderGrid();
  });

  // Initial render
  renderGrid();
});
