(async () => {
  const $ = selector => document.querySelector(selector);
  function newID() {
    if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
    // getRandomValues also works when HTTP does not qualify as a secure context.
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
    return [hex.slice(0,8), hex.slice(8,12), hex.slice(12,16), hex.slice(16,20), hex.slice(20)].join('-');
  }
  const pairing = new URLSearchParams(location.hash.slice(1)).get('pair');
  history.replaceState(null, '', location.pathname);
  // Chromium copies sessionStorage into editor-opened windows. The random
  // top-level context name is not copied and cannot be read by the editor.
  const binding = sessionStorage.getItem('factory-window');
  if (!binding || window.name !== binding) sessionStorage.removeItem('factory-control');
  let token = sessionStorage.getItem('factory-control') || '';
  const send = (path, body = {}) => fetch(path, {method:'POST', credentials:'omit',
      headers:{'Authorization':`Bearer ${token}`, 'Content-Type':'application/json'}, body:JSON.stringify(body)});
  async function request(path, body = {}) {
    const response = await send(path, body);
    const text = await response.text();
    let value;
    try { value = JSON.parse(text); }
    catch { throw new Error(`Factory request failed (HTTP ${response.status}): ${text || 'empty response'}`); }
    if (!response.ok) throw new Error(value.error);
    return value;
  }
  const element = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  // One small outline family; all icons share the same view box and stroke.
  const paths = {
    sandbox:['M12 3 3 7.5v9L12 21l9-4.5v-9L12 3Z','m3 7.5 9 4.5 9-4.5M12 12v9M7.5 5.25l9 4.5'],
    network:['M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Z','M3 12h18M12 3c-5 5-5 13 0 18 5-5 5-13 0-18Z'],
    destinations:['M10 13a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-2 2','M14 11a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l2-2'],
    approvals:['M12 3 4 6v6c0 5 8 9 8 9s8-4 8-9V6l-8-3Z','m8 12 3 3 5-6'],
    features:['M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z'],
    skills:['M4 3h12v18H4zM8 7h4M8 11h4M8 15h4M16 7h4v14h-4'],
    resources:['M6 6h12v12H6zM9 9h6v6H9z','M9 3v3m6-3v3M9 18v3m6-3v3M3 9h3m-3 6h3m12-6h3m-3 6h3'],
    directory:['M3 7V5h6l2 2h10v13H3V7Z'],
    packages:['m4 6 6 6-6 6M13 18h7'],
    connectors:['M8 3v4m8-4v4M6 7h12v3a6 6 0 0 1-12 0V7Zm6 9v5'],
    profile:['M6 3h9l4 4v14H6V3Z','M14 3v5h5M9 12h7M9 16h5'],
    search:['M11 3a8 8 0 1 0 0 16 8 8 0 0 0 0-16Zm6 14 4 4'],
    browser:['M3 4h18v16H3V4ZM3 9h18M7 6.5h.01M11 6.5h.01'],
    settings:['M4 7h16M4 17h16M8 4v6m8 4v6'],
    request:['M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9','M10 21h4M12 2V1'],
    fullscreen:['M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5'],
    download:['M12 3v12m-5-5 5 5 5-5M4 17v4h16v-4'],
    close:['m6 6 12 12M6 18 18 6'], back:['m14 5-7 7 7 7'], chevron:['m9 5 7 7-7 7']
  };
  function icon(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
    for (const [key,value] of Object.entries({viewBox:'0 0 24 24',fill:'none',stroke:'currentColor','stroke-width':'1.6','stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true',class:'icon'})) svg.setAttribute(key,value);
    for (const d of paths[name] || paths.settings) {
      const path = document.createElementNS(svg.namespaceURI,'path'); path.setAttribute('d',d); svg.append(path);
    }
    return svg;
  }
  document.querySelectorAll('[data-icon]').forEach(node=>node.replaceChildren(icon(node.dataset.icon)));
  const drafts = new Map();
  let reviewedDrafts = {};
  let reviewedValues = {}, reviewedBindings = {}, submittedValues = null;
  const choiceViews = new Map();
  const view = name => { $('#drawer').dataset.view = name; $('#welcome').hidden = name !== 'categories'; };
  let state, section, plan, pending = false, applying = false, submitting = false, exporting = false, generation = 0, displayedJob, categoryKey, editorRevision;
  let stateRequest = 0;
  let requestView = null, requestReview = null, requestBusy = false, requestReading = null;
  let discoveryRequest;
  const flatten = groups => groups.flatMap(group=>[group,...flatten(group.children || [])]);
  const sections = () => flatten(state?.controls || []);
  const findSection = id => sections().find(group=>group.id === id);
  const parentSection = id => sections().find(group=>group.children?.some(child=>child.id === id));
  function categoryFor(id) {
    let group = findSection(id), parent;
    while (group && (parent = parentSection(group.id))) group = parent;
    return group?.id;
  }
  const visible = (field,current) => Object.entries(field.visible_when || {}).every(([key,value])=>current[key] === value);
  const hasEdits = (group,current) => group.fields.some(field=>visible(field,current) && modified(field,current[field.key]));
  const draftEdited = id => { const draft = drafts.get(id); return draft && draft.section.action !== 'discover-skills' && (draft.staged || hasEdits(draft.section,draft.values)); };
  function markChanged(button, edited) {
    if (!button) return;
    button.classList.toggle('nav-dirty',Boolean(edited));
    button.querySelector('.changed-label')?.remove();
    if (edited) (button.querySelector('.nav-copy') || button).append(element('span','Changed','changed-label'));
  }
  let dismissedProgress;
  $('#dismiss-status').onclick = () => {
    if (applying) dismissedProgress = state.job.id;
    status('');
    $('#close').focus();
  };
  function status(text, error = false) {
    $('#dismiss-status').hidden = !text;
    if ($('#status').textContent !== text) $('#status').textContent = text;
    $('#status').setAttribute('role',error ? 'alert' : 'status');
    $('#status').dataset.error = String(error);
  }
  function toolbar(show) {
    $('#toolbar').hidden = !show;
    $('#handle').setAttribute('aria-expanded', String(show));
    $('#handle').setAttribute('aria-label', `${show ? 'Hide' : 'Show'} sandbox toolbar`);
    requestNotice();
  }
  function values() {
    return Object.fromEntries((section?.fields || []).map(field => {
      const input = document.getElementById(field.key);
      return [field.key, field.type === 'checkbox' ? input.checked : field.type === 'multi'
        ? [...input.querySelectorAll('input[data-choice-value]:checked')].map(option=>option.value)
        : field.type === 'rows' ? [...input.querySelectorAll('.data-row')].map(row=>Object.fromEntries(
          [...row.querySelectorAll('[data-column]')].map(cell=>[cell.dataset.column,cell.type === 'checkbox' ? cell.checked : cell.type === 'number' && cell.value !== '' ? Number(cell.value) : cell.value]))) : input.value];
    }));
  }
  function changed() {
    return Boolean(section && section.action !== 'discover-skills' && hasEdits(section,values())) || [...drafts.keys()].some(draftEdited);
  }
  function modified(field,value) {
    const normalized = item => field.type === 'multi' ? [...item].sort()
      : field.type === 'rows' ? item.map(row=>Object.fromEntries(field.columns.map(column=>[column.key,row[column.key]]))) : item;
    return JSON.stringify(normalized(value)) !== JSON.stringify(normalized(field.value));
  }
  function controls() {
    $('#export-settings').disabled = exporting || applying || Boolean(submitting);
    const current = section ? values() : {};
    for (const field of section?.fields || []) {
      document.getElementById(field.key).closest('.setting').hidden = !visible(field,current);
      document.getElementById(field.key).disabled = pending || Boolean(field.depends && !current[field.depends]);
      if (field.depends) document.getElementById(field.key+'-dependency').hidden = Boolean(current[field.depends]);
    }
    for (const group of section?.groups || []) {
      if (group.state_field) document.querySelector(`[data-field-group="${group.id}"] > summary`).textContent =
        group.label + ' · ' + (current[group.state_field] ? 'On' : 'Off');
    }
    $('#apply').hidden = false;
    $('#apply').disabled = pending || applying || !changed();
    $('#apply').textContent = applying ? 'Applying…' : pending ? 'Checking…' : plan ? 'Apply changes' : 'Review changes';
    $('#cancel').textContent = 'Close';
    $('#discard').hidden = !section || Boolean(plan) || applying || !(draftEdited(section.id) || hasEdits(section,current));
    const action = $('#section-action');
    if (action) action.disabled = pending || applying || Boolean(section?.action === 'import-skills' && !current.selected?.length);
    for (const button of document.querySelectorAll('#categories button,.connector-row,#close,#cancel,#discard,#section-back,#edit-change')) button.disabled = submitting;
    if (section) {
      const button = [...$('#categories').children].find(node=>node.dataset.section === categoryFor(section.id));
      const edited = hasEdits(section,current) || draftEdited(section.id) || flatten([findSection(categoryFor(section.id)) || section]).some(child=>draftEdited(child.id));
      markChanged(button,edited);
      if (button) {
        const group = findSection(button.dataset.section);
        if (group) button.querySelector('.nav-value').textContent = groupValue(group);
        button.title = edited ? 'Changed' : '';
      }
    }
    $('#request-approve').hidden = !requestView || requestView.state !== 'pending';
    $('#request-reject').hidden = !requestView || requestView.state !== 'pending';
    $('#request-approve').disabled = requestBusy || !requestReview?.ready || applying;
    $('#request-reject').disabled = Boolean(requestBusy || requestReading);
    $('#request-approve').textContent = requestBusy === 'approve' ? 'Approving…' : requestReview?.approve_label || 'Approve changes';
    $('#request-reject').textContent = requestBusy === 'reject' ? 'Rejecting…' : 'Reject request';
    $('#request-refresh').disabled = Boolean(requestBusy || requestReading);
    if (requestView) { $('#apply').hidden = true; $('#discard').hidden = true; }
  }
  function dirty() {
    remember();
    if (discoveryRequest) {
      const requestId = discoveryRequest; discoveryRequest = null;
      void request('/skills-cancel',{request:requestId}).catch(()=>{});
    }
    generation++;
    pending = false;
    plan = null;
    requestView = null; requestReview = null;
    $('#request-panel').hidden = true;
    $('#review').hidden = true;
    $('#section').hidden = !section;
    view(section ? 'section' : 'categories');
    controls();
    requestIndicator();
  }
  function remember() {
    if (!section) return;
    const current = values();
    const previous = drafts.get(section.id);
    if (section.id.startsWith('search-provider:') && previous && current.endpoint !== previous.values.endpoint) {
      if (current.api_key && current.api_key === previous.values.api_key) {
        current.api_key = ''; $('#api_key').value = '';
        status('The search endpoint changed. Re-enter its API key for the selected endpoint.');
      }
      if (current.remove_key && previous.values.remove_key) {
        current.remove_key = false; $('#remove_key').checked = false;
      }
    }
    const bindings = {...previous?.bindings};
    for (const key of ['api_key','remove_key']) if (current[key] && current[key] !== previous?.values[key]) bindings[key] = current.endpoint ?? null;
    if (previous?.staged || section.fields.some(field=>modified(field,current[field.key]))) drafts.set(section.id,{
      section,values:current,bindings,staged:previous?.staged || false,
      stamp: previous && JSON.stringify(previous.values) === JSON.stringify(current) ? previous.stamp : newID(),
    });
    else drafts.delete(section.id);
  }
  function clearSubmitted(versions, completed = null) {
    remember();
    for (const [id, stamp] of Object.entries(versions || {})) {
      if (drafts.get(id)?.stamp === stamp && (!completed || completed.has(id))) drafts.delete(id);
    }
  }
  function reconcileSubmitted(ownership, job) {
    const outcomes = new Map((job.steps || []).map(step=>[step.id,step.status]));
    for (const [id,stamp] of Object.entries(ownership.versions)) {
      const required = ownership.section_steps[id] || [];
      const complete = required.length > 0 && required.every(key=>outcomes.get(key) === 'completed');
      const draft = drafts.get(id), current = findSection(id);
      if (!draft) continue;
      const newer = draft.stamp !== stamp;
      if (complete && !newer) { drafts.delete(id); continue; }
      const previous = submittedValues?.id === job.id ? submittedValues.values[id] : null;
      const committed = required.includes('configuration') && outcomes.get('configuration') === 'completed';
      if (!current || !previous || (!complete && !committed)) continue;
      const next = Object.fromEntries(current.fields.map(field=>[field.key,field.value]));
      if (!complete) {
        if (previous.api_key && outcomes.get('save-keys') !== 'completed') next.api_key = previous.api_key;
        if (previous.remove_key && outcomes.get('save-keys') !== 'completed') next.remove_key = true;
      }
      if (newer) for (const [key,value] of Object.entries(draft.values)) {
        if (JSON.stringify(value) !== JSON.stringify(previous[key])) next[key] = value;
      }
      const endpoint = current.fields.find(field=>field.key === 'endpoint')?.value ?? null;
      for (const key of ['api_key','remove_key']) if (next[key]) {
        const oldBinding = submittedValues?.bindings[id]?.[key] ?? previous.endpoint ?? null;
        const binding = draft.bindings?.[key] ?? oldBinding;
        if (binding !== (next.endpoint ?? null) || (binding === oldBinding && binding !== endpoint)) {
          next[key] = key === 'api_key' ? '' : false;
          status('The search endpoint changed. Re-enter its API key or review key removal for the current endpoint before applying.',true);
        }
      }
      if (hasEdits(current,next)) drafts.set(id,{section:current,values:next,bindings:draft.bindings,staged:false,stamp:newID()});
      else drafts.delete(id);
    }
    if (submittedValues?.id === job.id) submittedValues = null;
  }
  function groupValue(group) {
    const draft = drafts.get(group.id)?.values;
    if (group.id === 'web-search' && draft?.enabled !== undefined) return draft.enabled ? 'On' : 'Off';
    if (group.status !== undefined) return group.status;
    if (group.children) return `${group.children.length} available`;
    if (group.id === 'profile') return group.folder ? 'Editable' : 'Read-only';
    // Only project values already used by the public summary. Credentials
    // and free-form input must never leak into navigation.
    const fields = group.fields.map(field => draft && (['select','checkbox','multi'].includes(field.type)
      || group.id === 'destinations' || field.key === 'memory') ? {...field,value:draft[field.key]} : field);
    const first = fields[0];
    if (!first) return '';
    if (first.type === 'select') return (first.choices.find(([,value])=>value === first.value)?.[0] || first.value).split(' — ')[0];
    if (group.id === 'destinations') return `${fields.find(field=>field.type === 'multi')?.value.length || 0} categories · ${fields.find(field=>field.type === 'textarea')?.value.split('\n').filter(line=>line.trim()).length || 0} custom`;
    if (first.type === 'checkbox') return group.fields.length === 1 ? (first.value ? 'On' : 'Off') : `${fields.filter(field=>field.type === 'checkbox' && field.value).length} enabled`;
    if (group.id === 'directory' && first.value === '.') return 'Workspace root';
    if (group.id === 'packages') return '';
    if (group.id === 'resources' && /^[0-9.]+g$/i.test(first.value)) return first.value.slice(0,-1) + ' GB memory';
    return first.value || 'Not set';
  }
  function navigation() {
    const groups = state?.controls || [];
    const key = JSON.stringify(groups.map(({id,label})=>[id,label]));
    if (key !== categoryKey) $('#categories').replaceChildren(...groups.map(group => {
      const button = element('button'); button.dataset.section = group.id;
      const copy = element('span',undefined,'nav-copy');
      copy.append(element('span',group.label,'nav-label'),element('span','','nav-value'));
      const arrow = icon('chevron'); arrow.classList.add('nav-chevron');
      button.append(icon(group.id === 'web-search' ? 'search' : group.id),copy,arrow);
      button.onclick = () => { remember(); choose(group.id); };
      return button;
    }));
    categoryKey = key;
    for (const group of groups) {
      const button = [...$('#categories').children].find(node=>node.dataset.section === group.id);
      button.querySelector('.nav-value').textContent = groupValue(group);
      const edited = flatten([group]).some(child=>draftEdited(child.id));
      markChanged(button,edited);
      button.title = edited ? 'Changed' : '';
      if (flatten([group]).some(child=>child.id === section?.id)) button.setAttribute('aria-current','page'); else button.removeAttribute('aria-current');
    }
  }
  function categories() {
    remember(); section = null;
    $('#section').hidden = true;
    navigation(); dirty();
  }
  function requestNotice() {
    const current = state?.settings_request;
    const shown = Boolean(current?.attention);
    $('#request-open').hidden = !shown;
    const hideAlert = !shown || !$('#toolbar').hidden;
    if (hideAlert && document.activeElement === $('#request-alert')) $('#handle').focus();
    $('#request-alert').hidden = hideAlert;
    const label = {pending:'Request',applying:'Applying',failed:'Failed',interrupted:'Interrupted',unavailable:'Check request'}[current?.state] || 'Request';
    $('#request-alert-label').textContent = label;
    const requestStatus = current?.status_label || 'Review request';
    const description = `Settings request · ${requestStatus}. Open details.`;
    for (const id of ['request-alert','request-open']) {
      const name = id === 'request-alert' && !description.toLowerCase().includes(label.toLowerCase()) ? `${label} · ${description}` : description;
      $('#'+id).setAttribute('aria-label',name);
      $('#'+id).title = description;
    }
    const announcement = shown ? `Settings request: ${requestStatus}.` : '';
    if ($('#request-announcement').textContent !== announcement) $('#request-announcement').textContent = announcement;
  }
  function requestIndicator() {
    const current = state?.settings_request;
    const shown = Boolean(current?.attention);
    requestNotice();
    $('#request-refresh').textContent = current?.id && requestView?.id && current.id !== requestView.id ? 'Review current request' : 'Refresh request';
    let button = $('#categories [data-request-nav]');
    if (!shown && !current?.id && !requestView) { button?.remove(); return; }
    if (!button) {
      button = element('button',undefined,'request-navigation'); button.dataset.requestNav = '';
      const copy = element('span',undefined,'nav-copy');
      copy.append(element('span','Settings request','nav-label'),element('span','','nav-value'));
      button.append(icon('request'),copy,icon('chevron')); button.onclick = () => openRequest();
      $('#categories').prepend(button);
    }
    button.querySelector('.nav-value').textContent = current?.status_label || 'Review request';
    if (requestView) button.setAttribute('aria-current','page'); else button.removeAttribute('aria-current');
  }
  function renderRequest(current, reviewed = null) {
    if (requestView?.id !== current.id) $('#request-information').open = false;
    requestView = current;
    requestReview = reviewed;
    $('#request-state').textContent = [current.label,current.status_label].filter(Boolean).join(' · ');
    $('#request-change-heading').textContent = current.change_heading || 'Requested change';
    $('#request-change-block').hidden = !(reviewed?.summary || current.summary || []).length;
    $('#request-effect-block').hidden = !(reviewed?.notes || []).length;
    const groups = reviewed?.groups || current.groups;
    $('#request-changes').replaceChildren(...(groups ? groups.map(group=>{
      const row = element('li',undefined,'request-group'), list = element('ul');
      list.append(...group.summary.map(line=>element('li',line)));
      row.append(element('h3',group.label),list); return row;
    }) : (reviewed?.summary || current.summary || []).map(line=>element('li',line))));
    const outcomes = {pending:'Not started',running:'In progress',completed:'Completed',failed:'Failed',uncertain:'Outcome unknown',restored:'Restored'};
    $('#request-results').hidden = !current.steps?.length;
    $('#request-results').replaceChildren(...(current.steps || []).map(step=>element('li',`${step.label}: ${outcomes[step.status] || step.status}`)));
    $('#request-effects').replaceChildren(...(reviewed?.notes || []).map(line=>element('li',line)));
    $('#request-information').hidden = !reviewed?.information?.length;
    $('#request-information ul').replaceChildren(...(reviewed?.information || []).map(line=>element('li',line)));
    const reason = reviewed?.reason ?? current.request?.reason;
    $('#request-reason-block').hidden = !reason;
    $('#request-reason').textContent = reason || '';
    $('#request-message').textContent = reviewed?.message || current.message || '';
    $('#request-diagnostic').hidden = !current.host_error;
    $('#request-diagnostic pre').textContent = current.host_error || '';
    $('#request-setup').hidden = !reviewed?.setup_section;
    $('#request-refresh').textContent = state?.settings_request?.id && state.settings_request.id !== current.id ? 'Review current request' : 'Refresh request';
    controls(); requestIndicator();
  }
  async function openRequest(id = state?.settings_request?.id, focus = true) {
    if (requestBusy) return;
    remember(); section = null; plan = null; pending = false;
    const owner = ++generation;
    requestReading = owner;
    if (requestView?.id !== id) $('#request-information').open = false;
    requestView = {id, state:'loading'}; requestReview = null;
    $('#section').hidden = true; $('#review').hidden = true; $('#job-output').hidden = true;
    $('#request-panel').hidden = false; $('#drawer').hidden = false; view('request');
    $('#settings').setAttribute('aria-expanded','true'); toolbar(false); navigation();
    renderRequest({id,state:'loading',status_label:'Loading request…'});
    if (focus) $('#request-title').focus();
    try {
      const current = await request('/request-status',id ? {id} : {});
      if (owner !== generation || !requestView) return;
      renderRequest(current);
      if (current.state === 'pending') {
        const reviewed = await request('/request-review',{id:current.id});
        if (owner !== generation || !requestView) return;
        renderRequest(current,reviewed);
      }
    } catch (error) {
      if (owner !== generation || !requestView) return;
      requestReview = null;
      renderRequest({...requestView,state:'unavailable',status_label:'Connection unavailable',message:error.message});
    } finally {
      if (requestReading === owner) { requestReading = null; controls(); }
    }
  }
  async function decideRequest(action) {
    const current = requestView, reviewed = requestReview;
    if (!current || requestBusy || requestReading || (action === 'approve' && !reviewed?.ready)) return;
    const owner = ++generation;
    requestBusy = action; controls();
    try {
      const result = await request(`/request-${action}`,action === 'approve' ? {review_id:reviewed.review_id} : {id:current.id});
      if (owner === generation && requestView) {
        requestReview = null;
        renderRequest({...current,...result,status_label:result.state === 'applying' ? 'Applying' : result.state === 'rejected' ? 'Rejected' : result.state === 'already_satisfied' ? 'Already available' : current.status_label});
      }
      if (result.job) state = {...state,job:result.job};
    } catch (error) {
      if (owner === generation && requestView) {
        requestReview = null; $('#request-message').textContent = error.message;
      }
    } finally {
      requestBusy = false; controls(); void pollState();
    }
  }
  $('#request-open').onclick = () => openRequest();
  $('#request-alert').onclick = () => openRequest();
  $('#request-back').onclick = () => { categories(); $('#categories button')?.focus(); };
  $('#request-refresh').onclick = () => openRequest();
  $('#request-setup').onclick = () => { const target = requestReview?.setup_section; if (target) choose(target); };
  $('#request-approve').onclick = () => decideRequest('approve');
  $('#request-reject').onclick = () => decideRequest('reject');
  function multi(field) {
    const group = element('fieldset'); group.id = field.key;
    group.append(element('legend',field.label));
    if (!field.choices.length) { group.append(element('p',field.empty_label || 'No choices available.','secondary')); return group; }
    const key = `${section.id}:${field.key}`;
    const grouped = Boolean(field.groups?.length);
    const view = (grouped && choiceViews.get(key)) || {query:'',text:'',open:new Set(),filteredClosed:new Set()};
    if (grouped) choiceViews.set(key,view);
    const search = element('input'); search.type = 'search'; search.placeholder = `Search ${field.label.toLowerCase()}`;
    search.value = view.text;
    search.setAttribute('aria-label',`Search ${field.label.toLowerCase()}`);
    const searchRow = element('div',undefined,'choice-search'); searchRow.append(icon('search'),search);
    const count = element('div',undefined,'choice-count'); count.setAttribute('aria-live','polite');
    const list = element('div',undefined,'choice-list');
    const empty = element('p',`No matching ${field.label.toLowerCase()}.`,'no-results'); empty.hidden = true;
    const rows = field.choices.map(([text,value])=>{
      const row = element('label',undefined,'choice-row');
      const check = element('input'); check.type = 'checkbox'; check.value = value; check.checked = field.value.includes(value);
      check.dataset.choiceValue = '';
      row.append(check,element('span',text)); return {row,check,text};
    });
    const byValue = new Map(rows.map(row=>[row.check.value,row]));
    const sections = (field.groups || []).map(definition=>{
      const members = definition.values.map(value=>byValue.get(value));
      const container = element('section',undefined,'choice-group'); container.dataset.choiceGroup = definition.id;
      const heading = element('div',undefined,'choice-group-heading');
      const all = element('input'); all.type = 'checkbox';
      all.setAttribute('aria-label',`Allow all ${definition.label}`);
      all.title = `Select or clear every category in ${definition.label}`;
      const title = element('h3');
      const toggle = element('button',undefined,'choice-group-disclosure'); toggle.type = 'button';
      toggle.setAttribute('aria-label',definition.label);
      const label = element('span',definition.label); label.id = `${field.key}-${definition.id}-title`;
      container.setAttribute('role','group'); container.setAttribute('aria-labelledby',label.id);
      const tally = element('span',undefined,'choice-group-count'); tally.id = `${field.key}-${definition.id}-count`;
      all.setAttribute('aria-describedby',tally.id); toggle.setAttribute('aria-describedby',tally.id);
      toggle.append(icon('chevron'),label,tally); title.append(toggle); heading.append(all,title);
      const children = element('div',undefined,'choice-group-members'); children.id = `${field.key}-${definition.id}-members`;
      toggle.setAttribute('aria-controls',children.id);
      children.append(...members.map(member=>member.row)); container.append(heading,children); list.append(container);
      all.addEventListener('input',()=>{ members.forEach(member=>{member.check.checked=all.checked;}); update(); });
      toggle.onclick = () => {
        const expanded = view.query ? view.filteredClosed : view.open;
        if (expanded.has(definition.id)) expanded.delete(definition.id); else expanded.add(definition.id);
        update();
      };
      return {definition,members,container,all,toggle,tally,children};
    });
    if (sections.length) list.classList.add('choice-groups'); else list.append(...rows.map(({row})=>row));
    function update() {
      const query = search.value.trim().toLocaleLowerCase();
      if (view.query !== query) view.filteredClosed.clear();
      view.query = query;
      view.text = search.value;
      rows.forEach(({row,text})=>{ row.hidden = !text.toLocaleLowerCase().includes(query); });
      for (const section of sections) {
        const {definition,members,container,all,toggle,tally,children} = section;
        if (definition.label.toLocaleLowerCase().includes(query)) members.forEach(({row})=>{row.hidden=false;});
        const selected = members.filter(({check})=>check.checked).length;
        all.checked = selected === members.length;
        all.indeterminate = selected > 0 && selected < members.length;
        tally.replaceChildren(document.createTextNode(`${selected} of ${members.length}`),element('span',' selected','visually-hidden'));
        const open = query ? !view.filteredClosed.has(definition.id) : view.open.has(definition.id);
        container.hidden = members.every(({row})=>row.hidden);
        children.hidden = !open;
        toggle.setAttribute('aria-expanded',String(open));
      }
      const matches = rows.filter(({row})=>!row.hidden).length;
      count.textContent = `${rows.filter(({check})=>check.checked).length} selected` + (query ? ` · ${matches} matching` : '');
      empty.hidden = matches !== 0;
    }
    // Filtering is navigation, never a settings edit. Hidden selections stay selected.
    search.addEventListener('input',event=>{ event.stopPropagation(); update(); });
    search.addEventListener('change',event=>event.stopPropagation());
    group.addEventListener('change',update);
    list.append(empty); group.append(searchRow,count,list); update();
    return group;
  }
  function rows(field) {
    const group = element('fieldset'); group.id = field.key;
    group.append(element('legend',field.label));
    const list = element('div',undefined,'data-rows');
    function add(value = {}) {
      const row = element('div',undefined,'data-row');
      const advanced = element('details',undefined,'row-advanced');
      advanced.append(element('summary','Advanced'));
      const inputs = new Map(), labels = new Map();
      for (const column of field.columns) {
        const label = element('label',column.label);
        if (column.wide) { label.classList.add('wide'); row.classList.add('has-wide-column'); }
        const input = element(column.type === 'select' ? 'select' : 'input');
        if (column.type !== 'select') input.type = column.type || 'text';
        input.dataset.column = column.key;
        if (column.choices) input.replaceChildren(...column.choices.map(([text,value])=>new Option(text,value)));
        if (column.type === 'checkbox') input.checked = value[column.key] ?? column.default ?? false;
        else input.value = value[column.key] ?? column.default ?? '';
        if (column.placeholder) input.placeholder = column.placeholder;
        if (column.type === 'checkbox') label.prepend(input); else label.append(input);
        inputs.set(column.key,input); labels.set(column.key,label);
        (column.advanced ? advanced : row).append(label);
      }
      function conditions() {
        for (const column of field.columns) {
          const input = inputs.get(column.key), label = labels.get(column.key);
          if (column.inferred_hosts) {
            let host; try { host = new URL(inputs.get('url').value).hostname.replace(/\.$/,''); } catch (_) { host = ''; }
            const inferred = column.inferred_hosts[host];
            label.hidden = !host || Boolean(inferred);
            if (inferred) input.value = inferred;
            else if (input.dataset.inferred) input.value = '';
            input.dataset.inferred = inferred || '';
          }
          if (column.visible_when) {
            label.hidden = !Object.entries(column.visible_when).every(([key,value])=>inputs.get(key)?.value === value);
            if (label.hidden && input.type === 'checkbox') input.checked = false;
          }
        }
      }
      row.addEventListener('input',conditions); row.addEventListener('change',conditions);
      if (advanced.children.length > 1) row.append(advanced);
      conditions();
      const remove = element('button','Remove','row-remove'); remove.type = 'button';
      remove.setAttribute('aria-label',`Remove ${field.row_label || 'row'}`);
      remove.onclick = () => { const next = row.nextElementSibling?.querySelector('[data-column]') || row.previousElementSibling?.querySelector('[data-column]') || button; row.remove(); dirty(); next.focus(); };
      row.append(remove); list.append(row); return row;
    }
    const button = element('button',field.add_label || 'Add row','add-row'); button.type = 'button';
    button.onclick = () => { const row = add(); dirty(); row.querySelector('input').focus(); };
    field.value.forEach(add); group.append(list,button); return group;
  }
  function choose(id, focus = true) {
    section = drafts.get(id)?.section || findSection(id);
    const saved = drafts.get(id)?.values;
    if (!section) return categories();
    navigation();
    if (focus && !applying && $('#job-output').hidden) status('');
    $('#section').hidden = false;
    $('#section-title').textContent = section.label;
    const parent = parentSection(id);
    $('#section-back').classList.toggle('nested-back',Boolean(parent));
    $('#section-back span:last-child').textContent = parent ? parent.label : 'All settings';
    $('#fields').replaceChildren(...section.fields.map(original => {
      const field = saved ? {...original,value:saved[original.key]} : original;
      const group = element('div',undefined,'setting');
      const label = element('label',field.label);
      label.htmlFor = field.key;
      if (section.fields.length === 1 && field.label === section.label) label.className = 'visually-hidden';
      const input = field.type === 'multi' ? multi(field) : field.type === 'rows' ? rows(field) : element(field.type === 'select' ? 'select' : field.type === 'textarea' ? 'textarea' : 'input');
      input.id = field.key;
      if (field.key === 'packages') input.placeholder = 'jq ripgrep';
      if (field.type === 'checkbox') {
        input.type = 'checkbox'; input.checked = field.value;
        label.prepend(input); group.append(label);
      } else if (field.type === 'multi' || field.type === 'rows') { group.append(input); } else {
        if (field.type === 'text' || field.type === 'password') input.type = field.type;
        if (field.type === 'password') { input.autocomplete = 'new-password'; input.spellcheck = false; }
        if (field.placeholder) input.placeholder = field.placeholder;
        if (field.choices?.length) input.replaceChildren(...field.choices.map(([text,value]) => new Option(text,value)));
        input.value = field.value;
        group.append(label,input);
      }
      input.addEventListener('input',dirty);
      input.addEventListener('change',dirty);
      if (field.depends) {
        const dependency = section.fields.find(candidate=>candidate.key === field.depends);
        const hint = element('small',`Select “${dependency.label}” first.`,'dependency');
        hint.id = field.key+'-dependency'; input.setAttribute('aria-describedby',hint.id); group.append(hint);
      }
      return group;
    }));
    for (const group of section.groups || []) {
      const fields = section.fields.filter(field=>field.group === group.id);
      if (!fields.length) continue;
      const fold = element('details',undefined,'field-group'); fold.dataset.fieldGroup = group.id;
      fold.append(element('summary',group.label));
      fold.open = !group.collapsed || Boolean(saved && fields.some(field=>modified(field,saved[field.key])));
      document.getElementById(fields[0].key).closest('.setting').before(fold);
      for (const field of fields) fold.append(document.getElementById(field.key).closest('.setting'));
    }
    if (section.fields.some(field=>field.key === 'voice_input_model')) {
      const picker = element('select'); picker.id = 'voice-discovered-model'; picker.setAttribute('aria-label','Discovered speech models'); picker.hidden = true;
      const result = element('p', '', 'secondary'); result.id = 'voice-model-status'; result.setAttribute('role','status');
      const discover = element('button','Find speech models'); discover.id = 'voice-model-discover'; discover.type = 'button';
      let scan = 0;
      const invalidate = () => { ++scan; picker.hidden = true; result.textContent = ''; discover.disabled = false; };
      for (const key of ['voice_input_source','voice_input_port','voice_input_url']) document.getElementById(key).addEventListener('input',invalidate);
      picker.onchange = () => { document.getElementById('voice_input_model').value = picker.value; dirty(); };
      discover.onclick = async () => {
        const attempt = ++scan, current = values();
        discover.disabled = true; result.textContent = 'Finding speech models…';
        try {
          const reply = await request('/voice-models',{source:current.voice_input_source,port:current.voice_input_port,url:current.voice_input_url});
          if (attempt !== scan || !discover.isConnected) return;
          picker.replaceChildren(new Option('Choose a speech model',''),...reply.models.map(model=>new Option(model,model)));
          picker.hidden = !reply.models.length;
          result.textContent = reply.models.length ? '' : 'No speech capability was advertised. Enter the service’s model ID manually.';
        } catch (error) { if (attempt === scan && discover.isConnected) result.textContent = error.message; }
        finally { if (attempt === scan && discover.isConnected) discover.disabled = false; }
      };
      const modelGroup = document.getElementById('voice_input_model').closest('.setting');
      modelGroup.before(discover,result,picker);
    }
    if (section.children) {
      const list = element('div',undefined,'connector-list');
      for (const child of section.children) {
        const button = element('button',undefined,'connector-row'); button.dataset.connector = child.id;
        const copy = element('span',undefined,'connector-copy');
        copy.append(element('strong',child.label));
        if (child.status) copy.append(element('span',child.status,'secondary'));
        button.append(icon(child.icon || 'connectors'),copy,icon('chevron'));
        button.onclick = () => { remember(); choose(child.id); };
        markChanged(button,draftEdited(child.id));
        list.append(button);
      }
      $('#fields').append(list);
    }
    for (const error of section.errors || []) $('#fields').append(element('p',error,'catalog-error'));
    if (section.action) {
      const action = element('button',section.action === 'discover-skills' ? 'Find skills' :
        section.id === 'profile' ? 'Add profile changes to review' : 'Add to review');
      action.id = 'section-action';
      action.onclick = async () => {
        if (section.action === 'discover-skills') {
          const owner = ++generation, current = values();
          const requestId = discoveryRequest = newID();
          pending = true; controls();
          try {
            const result = await request('/skills-discover',{...current,request:requestId});
            if (discoveryRequest === requestId) discoveryRequest = null;
            if (owner !== generation) return;
            const group = state.controls.find(group=>group.id === 'skills');
            group.children = group.children.filter(child=>!child.id.startsWith('skills-candidates:'));
            group.children.push(result); remember(); choose(result.id);
          } catch (error) { if (owner === generation) status(error.message,true); }
          finally { if (owner === generation) pending = false; controls(); }
        } else {
          remember();
          const current = values(), previous = drafts.get(section.id);
          drafts.set(section.id,{section,values:current,bindings:previous?.bindings,staged:true,stamp:previous?.stamp || newID()});
          dirty(); navigation(); status(section.label + ' added to the review.');
        }
      };
      $('#fields').append(action);
    }
    const description = section.description ? element('p',section.description,'secondary') : null;
    if (description) $('#fields').prepend(description);
    if (section.id === 'profile') {
      const facts = element('dl',undefined,'profile-facts');
      if (section.profile_name) facts.append(element('dt','Name'),element('dd',section.profile_name));
      if (section.services?.length) { facts.append(element('dt','Services'),element('dd',section.services.join(', '))); }
      if (section.folder) {
        facts.append(element('dt','Editable profile folder'),element('dd',section.folder),element('dt','Inside the sandbox'),element('dd',section.sandbox_folder));
        const instruction = element('p','Ask your agent to edit this copy, then review the changes here.','secondary');
        if (description) description.after(instruction); else $('#fields').prepend(instruction);
      }
      $('#fields').prepend(facts);
    }
    if (section.setup_actions?.length) {
      const setup = element('details',undefined,'credential-setup');
      setup.append(element('summary','Repository tokens'), element('p','Run the matching command on your computer. It asks for the token privately.'));
      for (const action of section.setup_actions) setup.append(element('strong',action.label),element('pre',action.command));
      const anchor = section.setup_after_field && document.getElementById(section.setup_after_field)?.closest('.setting');
      if (anchor) anchor.after(setup); else $('#fields').append(setup);
    }
    const help = section.fields.filter(field=>field.help);
    $('#help').hidden = !help.length && !section.documentation && !section.help_blocks?.length && !section.setup_command && !section.help && !section.facts?.length;
    $('#help').open = false;
    $('#help-content').replaceChildren(...help.map(field => {
      const paragraph = element('p');
      paragraph.append(element('strong',field.label + '. '),document.createTextNode(field.help));
      return paragraph;
    }));
    if (section.help) $('#help-content').append(element('p',section.help));
    for (const block of section.help_blocks || []) {
      $('#help-content').append(element(block.type === 'heading' ? 'h3' : 'p', block.text));
    }
    if (section.facts?.length) {
      const facts = element('dl',undefined,'profile-facts');
      for (const fact of section.facts) facts.append(element('dt',fact.label),element('dd',fact.value));
      $('#help-content').append(facts);
    }
    if (section.documentation) $('#help-content').append(element('p',section.documentation));
    if (section.documentation_url) {
      const link = element('a','Repository permissions and token setup');
      link.href = section.documentation_url; link.target = '_blank'; link.rel = 'noopener noreferrer';
      $('#help-content').append(link);
    }
    if (section.setup_command) {
      $('#help-content').append(element('p','Run on your computer to set up or replace credentials:'),element('pre',section.setup_command));
    }
    dirty();
    if (focus) $('#section-title').focus();
  }
  function close() {
    if (!applying && $('#job-output').hidden) status('');
    if (!exporting) $('#export-status').textContent = '';
    categories();
    $('#drawer').hidden = true;
    $('#settings').setAttribute('aria-expanded','false');
    $('#handle').focus();
  }
  $('#discard').onclick = () => { const id = section.id; drafts.delete(id); choose(id); };
  $('#edit-change').onclick = () => { dirty(); $('#section-title').focus(); };
  $('#section-back').onclick = () => {
    const id = section.id, parent = parentSection(id);
    if (parent) { remember(); choose(parent.id); [...document.querySelectorAll('.connector-row')].find(node=>node.dataset.connector === id)?.focus(); }
    else { categories(); [...$('#categories').children].find(node=>node.dataset.section === id)?.focus(); }
  };
  $('#handle').onclick = () => {
    if (!$('#drawer').hidden) { $('#drawer').hidden = true; $('#settings').setAttribute('aria-expanded','false'); }
    toolbar($('#toolbar').hidden);
  };
  $('#settings').onclick = () => {
    $('#drawer').hidden = false; $('#settings').setAttribute('aria-expanded','true'); toolbar(false);
    if (section) $('#fields input, #fields select, #fields textarea')?.focus();
    else if (matchMedia('(min-width:701px)').matches && state?.controls.length) choose(state.controls[0].id);
    else $('#categories button')?.focus();
  };
  $('#close').onclick = close;
  $('#cancel').onclick = close;
  $('#export-settings').onclick = async () => {
    const button = $('#export-settings');
    let downloadUrl;
    exporting = true; controls();
    const feedback = $('#export-status');
    feedback.textContent = ''; feedback.dataset.error = 'false'; feedback.setAttribute('role','status');
    button.querySelector('span:last-child').textContent = 'Exporting…';
    try {
      const response = await send('/export-settings');
      if (!response.ok) {
        const text = await response.text();
        let message;
        try { message = JSON.parse(text).error; } catch { message = text; }
        throw new Error(`Cannot export settings (HTTP ${response.status}): ${message || 'empty response'}`);
      }
      const blob = await response.blob();
      const link = element('a');
      downloadUrl = URL.createObjectURL(blob);
      link.href = downloadUrl;
      const filename = response.headers.get('Content-Disposition')?.split("filename*=UTF-8''")[1];
      link.download = filename ? decodeURIComponent(filename) : `${state?.name || 'sandbox'}-settings.zip`;
      document.body.append(link);
      link.click(); link.remove();
      const notices = JSON.parse(response.headers.get('X-Factory-Export-Notices') || '[]');
      feedback.textContent = ['Settings exported.', ...notices].join(' ');
    } catch (error) { feedback.textContent = error.message; feedback.dataset.error = 'true'; feedback.setAttribute('role','alert'); }
    finally {
      // Keep the URL alive until the browser has accepted the download.
      if (downloadUrl) setTimeout(()=>URL.revokeObjectURL(downloadUrl),0);
      exporting = false; controls();
      button.querySelector('span:last-child').textContent = 'Export settings';
    }
  };
  window.addEventListener('blur',()=>setTimeout(()=>{ if (document.activeElement === $('#editor')) toolbar(false); },0));
  document.addEventListener('keydown',event=>{
    if (event.key !== 'Escape' || submitting) return;
    const search = document.activeElement;
    if (search?.type === 'search' && search.value) { search.value = ''; search.dispatchEvent(new Event('input')); event.preventDefault(); return; }
    if (plan) { dirty(); $('#section-title').focus(); return; }
    if (!$('#drawer').hidden) close();
    else if (!$('#toolbar').hidden) { toolbar(false); $('#handle').focus(); }
  });
  $('#fullscreen').hidden = !document.fullscreenEnabled;
  $('#fullscreen').onclick = async () => {
    const exiting = Boolean(document.fullscreenElement);
    try { if (exiting) await document.exitFullscreen(); else await document.documentElement.requestFullscreen(); }
    catch (error) { toolbar(false); $('#drawer').hidden = false; status(`Could not ${exiting ? 'exit' : 'enter'} full screen: ${error.message}`,true); }
  };
  document.addEventListener('fullscreenchange',()=>{
    const label = document.fullscreenElement ? 'Exit full screen' : 'Full screen';
    $('#fullscreen span:last-child').textContent = label; $('#fullscreen').setAttribute('aria-label',label); $('#fullscreen').title = label;
  });
  function jobDiagnostics(job) {
    const errors = [job.error, ...(job.steps || []).map(step => step.error)].filter(Boolean);
    const verbose = errors.some(message => message.length > 200 || /[\r\n]|node:fs|Traceback|Command \[/.test(message));
    const output = [...new Set([...(verbose ? errors : []), job.output].filter(Boolean))].join('\n\n');
    return {verbose, output};
  }
  function render(next) {
    const initial = !state;
    state = next;
    document.title = `${state.name} · Factory`;
    $('#sandbox-name').textContent = state.name;
    $('#settings-name').textContent = state.name;
    const network = state.controls.find(group=>group.id === 'network').fields[0];
    $('#mode').textContent = network.choices.find(([,value])=>value === state.network)[0].split(' — ')[0];
    $('#mode').title = `${network.label}: ${$('#mode').textContent}`;
    if (initial || (!section && !requestView && categoryKey !== JSON.stringify(state.controls.map(({id,label})=>[id,label])))) categories();
    navigation();
    requestIndicator();
    applying = state.job?.status === 'running';
    // Track the ready editor's actual lifetime, independently of job feedback.
    // A request, CLI job or rollback can replace it while keeping the same URL.
    const editorChanged = state.editor && ($('#editor').dataset.origin !== state.editor ||
      Boolean(editorRevision && state.editor_revision && editorRevision !== state.editor_revision));
    if (!state.editor || editorChanged) {
      $('#hermes-login').hidden = true;
      $('#editor').hidden = false;
    }
    if (editorChanged) {
      // Delegate only to the authenticated editor's exact origin. The browser
      // still asks the user before granting microphone access.
      $('#editor').allow = `clipboard-read; clipboard-write; microphone ${new URL(state.editor).origin}`;
      const frame = $('#editor');
      frame.dataset.origin = state.editor;
      if (state.hermes || state.opencode) {
        const revision = state.editor_revision;
        if (state.opencode && frame.hasAttribute('src')) frame.src = 'about:blank';
        frame.title = state.opencode ? 'OpenCode Web' : 'Hermes Webapp';
        request(state.opencode ? '/opencode-launch' : '/hermes-launch', {revision}).then(({url, sign_in}) => {
          if (state.editor_revision !== revision) return;
          if (state.hermes && sign_in && new URL(sign_in).protocol === 'https:') {
            const link = $('#hermes-login a');
            link.textContent = 'Open ' + sign_in + ' in a new tab';
            link.href = sign_in;
            frame.hidden = true;
            $('#hermes-login').hidden = false;
          } else if (new URL(url).origin === state.editor) frame.src = url;
        }).catch(error => {
          if (state.editor_revision === revision) status(error.message, true);
        });
      } else {
        frame.src = state.editor;
      }
    }
    if (state.editor && state.editor_revision) editorRevision = state.editor_revision;
    $('#connection').textContent = state.editor || applying ? '' : 'The browser editor is not running. Open this sandbox from Factory to reconnect.';
    if (applying && !state.job.request_id) {
      sessionStorage.setItem('factory-watched-job',state.job.id);
      if (dismissedProgress !== state.job.id) {
        status(`${state.job.title || 'Settings'}: applying. You can close this panel; the operation will continue.`);
      }
    } else if (state.job && !state.job.request_id && displayedJob !== state.job.id && sessionStorage.getItem('factory-watched-job') === state.job.id) {
      displayedJob = state.job.id;
      sessionStorage.removeItem('factory-watched-job');
      let selected = section?.id;
      const ownership = JSON.parse(sessionStorage.getItem('factory-job-owner') || 'null');
      const applied = ownership?.id === state.job.id ? ownership.section : null;
      if (selected) remember();
      if (ownership?.id === state.job.id) sessionStorage.removeItem('factory-job-owner');
      if (ownership?.id === state.job.id && ownership.versions) {
        reconcileSubmitted(ownership,state.job);
      }
      const {verbose, output} = jobDiagnostics(state.job);
      if (state.job.status === 'succeeded') {
        if (applied && !ownership.versions) drafts.delete(applied);
        if (selected === applied && ownership?.root &&
            (!findSection(selected) || parentSection(selected)?.id !== ownership.parent)) selected = ownership.root;
        if (selected) choose(selected); else categories();
        status(state.job.completion || 'Settings updated.');
      } else {
        if (selected) choose(selected,false); else categories();
        const failure = state.job.status === 'uncertain' || state.job.steps?.some(step=>step.status === 'uncertain')
          ? 'Some changes could not be confirmed. Check the saved settings before retrying.'
          : 'Some settings failed to apply. Check the results and diagnostic output before retrying.';
        status(verbose ? failure : state.job.error || 'Settings failed to apply. Check the saved settings before retrying.',true);
        $('#drawer').hidden = false;
        $('#settings').setAttribute('aria-expanded','true');
        toolbar(false);
        dirty();
      }
      $('#job-output').open = false;
      $('#job-output').hidden = !output;
      $('#job-output pre').textContent = output;
      if (verbose && state.job.status !== 'succeeded') {
        $('#job-output summary').focus();
        $('#job-output').scrollIntoView({block:'nearest'});
      }
    }
    $('#job-steps').replaceChildren(...(state.job?.steps || []).map(step=>{
      const labels = {pending:'Not started',queued:'Queued',running:'Running',completed:'Completed',failed:'Failed',uncertain:'Failed (outcome unknown)',restored:'Restored',cancelled:'Cancelled'};
      const marks = {pending:'○',queued:'◷',running:'◌',completed:'✓',failed:'✕',uncertain:'⚠',restored:'↶',cancelled:'⊘'};
      const row = element('li');
      row.dataset.state = step.status;
      const mark = element('span', marks[step.status] || '?', 'result-icon');
      mark.setAttribute('aria-hidden','true');
      row.append(mark,element('strong',step.label + ': '),document.createTextNode(labels[step.status] || step.status));
      if (step.error && !jobDiagnostics(state.job).verbose) row.append(element('p',step.error));
      return row;
    }));
    $('#job-steps').hidden = Boolean(plan) || Boolean(requestView) || !state.job?.steps?.length;
    const watched = state.settings_request;
    // A watch snapshot can lag a completed decision. Never move a locally
    // acknowledged outcome back to pending. Shared host status reconciles a
    // dead worker; UI refreshes use that result without extra engine calls.
    if (requestView && !requestBusy && requestView.state !== 'loading' && requestView.id === watched?.id &&
        requestView.state !== watched.state && (requestView.state === 'pending' || watched.state !== 'pending')) {
      void openRequest(requestView.id,false);
    }
    if (section && !pending && !applying && !plan) {
      const nextSection = findSection(section.id);
      const current = values();
      if (!nextSection) {
        const previous = section; categories();
        status(previous.id === 'destinations' ? 'Network mode is now Unrestricted. Allowed destinations apply only in Restricted mode.' : `${previous.label} is no longer available. Choose a current setting.`);
      } else if (!hasEdits(section,current) && JSON.stringify(section) !== JSON.stringify(nextSection)) {
        const focus = document.activeElement?.id, connector = document.activeElement?.dataset.connector;
        drafts.delete(section.id); choose(section.id,false);
        if (focus) document.getElementById(focus)?.focus();
        else if (connector) [...document.querySelectorAll('.connector-row')].find(node=>node.dataset.connector === connector)?.focus();
      }
    }
    controls();
  }
  function changeNode(change) {
      if (change.type === 'packages') {
        const list = element('ul'); change.after.forEach(name=>list.append(element('li',name))); return list;
      }
      const display = value => change.type === 'checkbox' ? (value ? 'On' : 'Off')
        : (change.choices?.find(([,key])=>key === value)?.[0] || value || 'None');
      if (change.type === 'textarea' || change.type === 'multi' || change.type === 'rows') {
        const details = element('details');
        details.open = Boolean(change.expanded);
        const text = value => Array.isArray(value) ? value.map(item=>typeof item === 'object' ? Object.entries(item).map(([key,value])=>`${key}: ${value}`).join(' · ') : display(item)).join('\n') || 'None' : value || 'None';
        details.append(element('summary',change.label),element('strong','Current'),element('pre',text(change.before)),
                       element('strong','Selected'),element('pre',text(change.after)));
        return details;
      }
      const row = element('div',undefined,'change-row');
      const values = element('div',undefined,'change-values');
      values.append(element('span',display(change.before),'change-before'),element('span','→'),element('span',display(change.after),'change-after'));
      row.append(element('strong',change.label),values); return row;
  }
  function showReview(result) {
    $('#change').replaceChildren();
    $('#review-help').replaceChildren();
    $('#job-steps').hidden = true;
    if (result.groups) {
      function groupNode(group, nested = false) {
        const block = element('section',undefined,'review-group');
        block.append(element(nested ? 'h4' : 'h3',group.label));
        if (group.children) block.append(...group.children.map(child=>groupNode(child,true)));
        else block.append(...group.changes.map(changeNode));
        return block;
      }
      $('#change').append(...(result.review_groups || result.groups).map(group=>groupNode(group)));
    } else $('#change').append(...(result.summary || []).map(changeNode));
    if (result.packages?.length && !result.groups) $('#change').append(element('p',`Install: ${result.packages.join(', ')}`));
    if (result.instructions?.length) {
      const details = element('details'); details.append(element('summary','Instructions for the coding agent'),element('pre',Array.isArray(result.instructions) ? result.instructions.join('\n\n') : result.instructions));
      $('#review-help').append(details);
    }
    if (result.information?.length) {
      const details = element('details'); details.append(element('summary','More information'));
      const list = element('ul'); result.information.forEach(line=>list.append(element('li',line)));
      details.append(list); $('#review-help').append(details);
    }
    $('#effect').replaceChildren(...result.notes.map(note=>element('li',note)));
    const profile = result.profile || result;
    for (const [key,label] of [['added_services','Services to add'],['replaced_services','Services to replace'],['removed_services','Services to remove']]) {
      if (profile[key]?.length) { const row = element('div',undefined,'change-row'); row.append(element('strong',label),element('span',profile[key].join(', '))); $('#change').append(row); }
    }
    if (profile.retained_volumes?.length) {
      const details = element('details'); details.append(element('summary','Service data kept for recovery'));
      const list = element('ul'); profile.retained_volumes.forEach(name=>list.append(element('li',name))); details.append(list); $('#change').append(details);
    }
    if (profile.shared_with?.length) $('#change').append(element('p',`Profile folder shared with ${profile.shared_with.join(', ')}. Applying here updates only this sandbox.`));
    $('#review-files').replaceChildren();
    if (profile.diff !== undefined) {
      const details = element('details'); details.append(element('summary',`File changes (${profile.changes.length})`));
      const files = element('ul'); profile.changes.forEach(name=>files.append(element('li',name))); details.append(files);
      const diff = element('pre');
      profile.diff.split('\n').forEach(line=>diff.append(element('span',line+'\n',line.startsWith('---') || line.startsWith('+++') || line.startsWith('@@') ? 'diff-heading' : line.startsWith('+') ? 'diff-add' : line.startsWith('-') ? 'diff-remove' : '')));
      details.append(diff); $('#review-files').append(details);
    }
    $('#review').hidden = false; $('#section').hidden = true; view('review');
    $('#review h2').focus();
  }
  async function pollState() {
    // Apply must record which job owns the draft before a poll can deliver its result.
    const owner = ++stateRequest;
    try {
      const next = await request('/state');
      if (owner === stateRequest && !submitting) render(next);
    } catch (error) {
      if (owner === stateRequest && !submitting) $('#connection').textContent = error.message;
    }
  }
  $('#apply').onclick = async () => {
    const owner = ++generation;
    pending = true; submitting = plan ? owner : false; controls(); status(''); $('#job-output').hidden = true;
    try {
      if (!plan) {
        remember();
        const selected = [...drafts].filter(([id,draft])=>draft.section.action !== 'discover-skills' && draftEdited(id));
        const rows = selected.map(([id,draft])=>{
          const group = draft.section, current = draft.values;
          const edits = Object.fromEntries(group.fields.filter(field=>visible(field,current) &&
            (group.action || modified(field,current[field.key]))).map(field=>[field.key,current[field.key]]));
          if (group.settings_revision) edits.settings_revision = group.settings_revision;
          return {section:id,values:edits};
        });
        reviewedDrafts = Object.fromEntries(selected.map(([id,draft])=>[id,draft.stamp]));
        reviewedValues = Object.fromEntries(selected.map(([id,draft])=>[id,structuredClone(draft.values)]));
        reviewedBindings = Object.fromEntries(selected.map(([id,draft])=>[id,structuredClone(draft.bindings || {})]));
        const result = await request('/preview',{sections:rows});
        if (owner !== generation) return;
        plan = result; showReview(result);
      } else {
        const submittedSection = section?.id;
        const submitted = {...reviewedDrafts};
        const sectionSteps = plan.section_steps || {};
        const result = await request('/apply',{plan:plan.id});
        if (result.job) {
          submittedValues = {id:result.job.id,values:reviewedValues,bindings:reviewedBindings};
          sessionStorage.setItem('factory-job-owner',JSON.stringify({id:result.job.id,section:submittedSection,versions:submitted,section_steps:sectionSteps,
            parent:parentSection(submittedSection)?.id,root:categoryFor(submittedSection)}));
          sessionStorage.setItem('factory-watched-job',result.job.id);
        }
        // A submitted job belongs to the sandbox even if its panel was closed.
        if (result.job) { dirty(); render({...state,job:result.job}); }
        else { const selected = section?.id; clearSubmitted(submitted); render(await request('/state')); if (selected) choose(selected); else categories(); status(result.notes.join(' ')); }
        plan = null; $('#review').hidden = true;
      }
    } catch (error) {
      if (owner !== generation) return;
      dirty(); status(error.message,true);
    } finally {
      if (submitting === owner) {
        submitting = false;
        void pollState();
      }
      if (owner === generation) pending = false;
      controls();
    }
  };
  controls();
  try {
    if (pairing) {
      const windowBinding = 'factory-' + newID();
      token = (await request('/pair',{code:pairing})).token;
      window.name = windowBinding;
      sessionStorage.setItem('factory-window',window.name);
      sessionStorage.setItem('factory-control',token);
    }
    render(await request('/state'));
    async function poll() {
      await pollState();
      setTimeout(poll,1500);
    }
    setTimeout(poll,1500);
  } catch (error) { $('#drawer').hidden = false; status(error.message,true); }
})();
