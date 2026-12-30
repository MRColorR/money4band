window.onload = () => {
    // Legacy table script: use the dashboard i18n when a page loads it,
    // otherwise fall back to the original English strings.
    const fallback = {
      "legacy.active": "[ACTIVE]",
      "legacy.inactive": "[INACTIVE]",
      "catalog.builtin": "builtin",
      "nav.label": "Dashboard",
      "legacy.inviteFriends": "Invite friends",
      "legacy.website": "Website",
      "legacy.code": "(code: {code})",
    };
    const t = window.m4bI18n?.t ?? ((key, params) =>
      (fallback[key] || key).replace(/\{(\w+)\}/g,
        (match, name) => params?.[name] ?? match));
    const validUrl = (...urls) => urls.find(
      url => typeof url === 'string' && /^https?:\/\//.test(url)
    ) || '';
    m4bFetch('/api/config/app')
      .then(response => response.json())
      .then(config => {
        const tableBody = document.querySelector('.u-table-body');

        // Function to create rows for each app category
        const createAppRows = (entries, categoryTitle, isActive) => {
          if (!entries || entries.length === 0) return;

          const categoryHeader = document.createElement('tr');
          const categoryTitleCell = document.createElement('td');
          categoryTitleCell.colSpan = 3;
          categoryTitleCell.style.fontWeight = 'bold';
          const statusBadge = isActive
            ? '<span style="color:green">' + t("legacy.active") + '</span>'
            : '<span style="color:red">' + t("legacy.inactive") + '</span>';
          categoryTitleCell.innerHTML = `${categoryTitle} ${statusBadge}`;
          categoryHeader.appendChild(categoryTitleCell);
          tableBody.appendChild(categoryHeader);

          entries.forEach((app, index) => {
            const tr = document.createElement('tr');
            tr.style.height = '52px';
            if (!isActive) tr.style.opacity = '0.6';

            const tdName = document.createElement('td');
            tdName.className = 'u-border-2 u-border-grey-10 u-border-no-left u-border-no-right u-table-cell';
            tdName.textContent = `${app.name} [${app._source || t('catalog.builtin')}]`;
            tdName.title = app.additional_details || '';

            const tdDashboard = document.createElement('td');
            tdDashboard.className = 'u-border-2 u-border-grey-10 u-border-no-left u-border-no-right u-table-cell';
            const dashLink = document.createElement('a');
            dashLink.className = `u-active-none u-border-none u-btn u-button-link u-button-style u-hover-none u-none u-text-palette-1-base u-btn-${index+1}`;
            const dashboardUrl = validUrl(app.dashboard);
            if (dashboardUrl) dashLink.href = dashboardUrl;
            dashLink.target = '_blank';
            dashLink.rel = 'nofollow';
            dashLink.textContent = dashboardUrl ? t('nav.label') : '-';
            tdDashboard.appendChild(dashLink);

            const tdInvite = document.createElement('td');
            tdInvite.className = 'u-border-2 u-border-grey-10 u-border-no-left u-border-no-right u-table-cell';
            const inviteLink = document.createElement('a');
            inviteLink.className = `u-active-none u-border-none u-btn u-button-link u-button-style u-hover-none u-none u-text-palette-1-base u-btn-${index+2}`;
            const primaryReferral = Array.isArray(app.referrals) && app.referrals.length > 0 ? app.referrals[0] : null;
            const pickedUrl = typeof app.picked_referral_url === 'string' ? app.picked_referral_url : '';
            const referralUrl = validUrl(pickedUrl, primaryReferral && primaryReferral.url);
            const websiteUrl = validUrl(referralUrl, app.app_details && app.app_details.official_url, app.dashboard);
            if (websiteUrl) inviteLink.href = websiteUrl;
            inviteLink.target = '_blank';
            inviteLink.textContent = referralUrl ? t('legacy.inviteFriends') : (websiteUrl ? t('legacy.website') : '-');
            tdInvite.appendChild(inviteLink);
            const selectedReferral = pickedUrl && Array.isArray(app.referrals)
              ? app.referrals.find(referral => referral.url === pickedUrl)
              : primaryReferral;
            let code = selectedReferral && typeof selectedReferral.code === 'string'
              ? selectedReferral.code.trim() : '';
            if (!code && websiteUrl) {
              try {
                const urlCode = new URL(websiteUrl).searchParams.get('code');
                if (urlCode && urlCode.length <= 10) code = urlCode;
              } catch {
                // A malformed catalog URL must not prevent other rows from loading.
              }
            }
            if (code) {
              const codeLabel = document.createElement('span');
              codeLabel.textContent = ' ' + t('legacy.code', { code });
              tdInvite.appendChild(codeLabel);
            }

            tr.appendChild(tdName);
            tr.appendChild(tdDashboard);
            tr.appendChild(tdInvite);

            tableBody.appendChild(tr);
          });
        };

        // Render all categories (active first, then inactive)
        const categories = Object.keys(config).filter(
          key => config[key] && typeof config[key] === 'object' && Array.isArray(config[key].entries)
        );
        const active = categories.filter(c => config[c].active);
        const inactive = categories.filter(c => !config[c].active);

        for (const cat of [...active, ...inactive]) {
          const title = cat.charAt(0).toUpperCase() + cat.slice(1);
          createAppRows(config[cat].entries, title, config[cat].active);
        }
      })
      .catch(error => console.error('Error:', error));
  };
