// AutoForm Web Dashboard — Client Controller

const state = {
  schemas: [],
  dataFiles: [],
  projects: [],
  projectsCollapsed: localStorage.getItem('af_proj_collapsed') === '1',
  selectedSchema: localStorage.getItem('af_schema') || '',
  selectedData: localStorage.getItem('af_data') || '',
  selectedSheet: localStorage.getItem('af_sheet') || '',
  mappingFields: [],
  mappingColumns: [],
  sampleRow: {},
  mappingDirty: false,
  stateRows: [],
  lastJobRunning: false,
  lastJobSnap: null,
  sse: null,
};

const $ = (id) => document.getElementById(id);

function escHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function fmtSecs(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const pad = (n) => String(n).padStart(2, '0');
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function fmtDurationHuman(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  if (sec < 60) return `${sec} giây`;
  const h = Math.floor(sec / 3600);
  const m = Math.round((sec % 3600) / 60);
  return h > 0 ? `~${h} giờ ${m} phút` : `~${m} phút`;
}

function fmtBytes(b) {
  if (b < 1024) return `${b} B`;
  if (b < 1048576) return `${(b / 1024).toFixed(1)} KB`;
  return `${(b / 1048576).toFixed(1)} MB`;
}

function toast(msg, type = 'info') {
  const box = $('toastContainer');
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

function openModal(id) { $(id).classList.add('open'); }
function closeModal(id) { $(id).classList.remove('open'); }
window.closeModal = closeModal;

function openLightbox(url, title) {
  $('lightboxTitle').textContent = title || 'Ảnh chụp màn hình';
  $('lightboxImg').src = url;
  $('lightboxDownload').href = url;
  openModal('lightboxModal');
}
window.openLightbox = openLightbox;

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  let data = null;
  try { data = await res.json(); } catch (_) {}
  if (!res.ok) {
    const detail = data?.detail || `Lỗi HTTP ${res.status}`;
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return data;
}

// =========================================================================
// Tabs & Context Selectors
// =========================================================================
function switchTab(name) {
  document.querySelectorAll('.tab-btn').forEach((b) => {
    b.classList.toggle('active', b.dataset.tab === name);
  });
  document.querySelectorAll('.tab-panel').forEach((p) => {
    p.classList.toggle('active', p.id === `tab-${name}`);
  });
  if (name === 'map') loadMappingView();
  if (name === 'run') refreshRunPreview();
  if (name === 'monitor') {
    loadStateView();
    loadAllScreenshots();
  }
}

document.querySelectorAll('.tab-btn').forEach((btn) => {
  btn.addEventListener('click', () => switchTab(btn.dataset.tab));
});

$('livePill').addEventListener('click', () => switchTab('monitor'));
$('btnGoMap').addEventListener('click', () => switchTab('map'));
$('btnGoRun').addEventListener('click', () => {
  if (state.mappingDirty) {
    toast('Hãy bấm "Lưu ánh xạ" trước khi sang bước chạy.', 'warn');
    return;
  }
  switchTab('run');
});

function setSelectedSchema(name) {
  state.selectedSchema = name || '';
  localStorage.setItem('af_schema', state.selectedSchema);
  $('ctxSchema').value = state.selectedSchema;
  renderSchemaList();
  renderProjectsPanel();
  updateOpenFormButton();
  onContextChanged();
}

function setSelectedData(name) {
  state.selectedData = name || '';
  localStorage.setItem('af_data', state.selectedData);
  $('ctxData').value = state.selectedData;
  updateSheetSelector();
  renderDataList();
  onContextChanged();
}

function updateSheetSelector() {
  const info = state.dataFiles.find((f) => f.name === state.selectedData);
  const sheets = info?.sheets || [];
  const wrap = $('ctxSheetWrap');
  const sel = $('ctxSheet');
  if (sheets.length > 0) {
    wrap.style.display = 'flex';
    sel.innerHTML = sheets.map((s) => `<option value="${escHtml(s)}">${escHtml(s)}</option>`).join('');
    if (sheets.includes(state.selectedSheet)) {
      sel.value = state.selectedSheet;
    } else {
      state.selectedSheet = sheets[0];
      sel.value = state.selectedSheet;
      localStorage.setItem('af_sheet', state.selectedSheet);
    }
  } else {
    wrap.style.display = 'none';
    sel.innerHTML = '';
    state.selectedSheet = '';
  }
}

function onContextChanged() {
  state.mappingDirty = false;
  $('mapUnsavedAlert').style.display = 'none';
  loadDataPreview();
  const activeTab = document.querySelector('.tab-btn.active')?.dataset.tab;
  if (activeTab === 'map') loadMappingView();
  if (activeTab === 'run') refreshRunPreview();
  if (activeTab === 'monitor') loadStateView();
}

$('ctxSchema').addEventListener('change', (e) => setSelectedSchema(e.target.value));
$('ctxData').addEventListener('change', (e) => setSelectedData(e.target.value));
$('ctxSheet').addEventListener('change', (e) => {
  state.selectedSheet = e.target.value;
  localStorage.setItem('af_sheet', state.selectedSheet);
  onContextChanged();
});
$('btnRefreshAll').addEventListener('click', () => loadOverview(true));

// =========================================================================
// Load Overview (Tab 1)
// =========================================================================
async function loadOverview(showToast = false) {
  try {
    const res = await api('/api/overview');
    state.schemas = res.schemas || [];
    state.dataFiles = res.data_files || [];
    state.projects = res.projects || [];

    // Populate top selectors
    const scSel = $('ctxSchema');
    scSel.innerHTML = state.schemas.length
      ? state.schemas.map((s) => `<option value="${escHtml(s.name)}">${escHtml(s.name)} — ${escHtml(s.title)}</option>`).join('')
      : '<option value="">(Chưa có schema)</option>';

    if (!state.schemas.some((s) => s.name === state.selectedSchema)) {
      state.selectedSchema = state.schemas[0]?.name || '';
      localStorage.setItem('af_schema', state.selectedSchema);
    }
    scSel.value = state.selectedSchema;

    const dtSel = $('ctxData');
    dtSel.innerHTML = state.dataFiles.length
      ? state.dataFiles.map((d) => `<option value="${escHtml(d.name)}">${escHtml(d.name)}</option>`).join('')
      : '<option value="">(Chưa có file dữ liệu)</option>';

    if (!state.dataFiles.some((d) => d.name === state.selectedData)) {
      state.selectedData = state.dataFiles[0]?.name || '';
      localStorage.setItem('af_data', state.selectedData);
    }
    dtSel.value = state.selectedData;

    updateSheetSelector();
    renderSchemaList();
    renderDataList();
    renderProjectsPanel();
    updateOpenFormButton();
    await loadDataPreview();

    if (res.job) applyJobSnapshot(res.job);
    if (showToast) toast('Đã làm mới danh sách biểu mẫu và dữ liệu.', 'success');
  } catch (err) {
    toast(err.message, 'error');
  }
}

function renderSchemaList() {
  const wrap = $('schemaList');
  $('schemaCountBadge').textContent = `${state.schemas.length} form`;
  if (!state.schemas.length) {
    wrap.innerHTML = '<div class="empty-state">Chưa có schema nào. Hãy dán link form ở trên để quét.</div>';
    return;
  }
  wrap.innerHTML = state.schemas.map((s) => {
    const active = s.name === state.selectedSchema ? 'selected' : '';
    const st = s.state_summary || { SUCCESS: 0, FAILED: 0 };
    return `
      <div class="item-card ${active}" data-schema="${escHtml(s.name)}">
        <div>
          <div class="item-title">${escHtml(s.title || s.name)}</div>
          <div class="item-meta"><code>${escHtml(s.name)}</code> · ${s.fields_count} trường (${s.mapped_count} đã ghép) · ${escHtml(s.platform || 'web')}</div>
        </div>
        <div class="btn-group">
          ${st.SUCCESS ? `<span class="badge badge-green">✓ ${st.SUCCESS}</span>` : ''}
          ${st.FAILED ? `<span class="badge badge-red">✖ ${st.FAILED}</span>` : ''}
          ${s.url ? `<a class="btn btn-sm" href="${escHtml(s.url)}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">Mở form ↗</a>` : ''}
        </div>
      </div>`;
  }).join('');

  wrap.querySelectorAll('.item-card').forEach((el) => {
    el.addEventListener('click', () => setSelectedSchema(el.dataset.schema));
  });
}

function renderDataList() {
  const wrap = $('dataList');
  $('dataCountBadge').textContent = `${state.dataFiles.length} tệp`;
  if (!state.dataFiles.length) {
    wrap.innerHTML = '<div class="empty-state">Chưa có file dữ liệu nào trong <code>data\\</code>.</div>';
    return;
  }
  wrap.innerHTML = state.dataFiles.map((d) => {
    const active = d.name === state.selectedData ? 'selected' : '';
    const sheetHint = d.sheets?.length ? ` · ${d.sheets.length} sheet` : '';
    return `
      <div class="item-card ${active}" data-file="${escHtml(d.name)}">
        <div>
          <div class="item-title">${escHtml(d.name)}</div>
          <div class="item-meta">${fmtBytes(d.size)}${sheetHint} · sửa lúc ${escHtml(d.modified.replace('T', ' '))}</div>
        </div>
        <span class="badge badge-blue">${escHtml(d.ext)}</span>
      </div>`;
  }).join('');

  wrap.querySelectorAll('.item-card').forEach((el) => {
    el.addEventListener('click', () => setSelectedData(el.dataset.file));
  });
}

async function loadDataPreview() {
  const wrap = $('dataPreviewWrap');
  if (!state.selectedData) {
    $('previewSubtitle').textContent = 'Chọn một tệp dữ liệu để xem nội dung.';
    wrap.innerHTML = '<div class="empty-state">Chưa chọn tệp dữ liệu.</div>';
    return;
  }
  try {
    const qs = new URLSearchParams({ file: state.selectedData, limit: '25' });
    if (state.selectedSheet) qs.set('sheet', state.selectedSheet);
    const res = await api(`/api/data/preview?${qs}`);
    $('previewSubtitle').textContent = `${res.file} — ${res.total_rows} dòng, ${res.columns.length} cột (hiển thị tối đa 25 dòng đầu)`;
    const thead = `<tr><th>#</th><th>Thao tác</th>${res.columns.map((c) => `<th>${escHtml(c)}</th>`).join('')}</tr>`;
    const tbody = res.rows.map((r, i) => `
      <tr>
        <td class="mono" style="color:var(--text-muted);">${i + 1}</td>
        <td><button class="btn btn-sm" onclick="openEditRowModal(${i + 1})">Sửa</button></td>
        ${res.columns.map((c) => `<td>${escHtml(String(r[c] ?? '').slice(0, 80))}</td>`).join('')}
      </tr>`).join('');
    wrap.innerHTML = `<table><thead>${thead}</thead><tbody>${tbody}</tbody></table>`;
  } catch (err) {
    wrap.innerHTML = `<div class="alert alert-danger" style="margin:12px;">${escHtml(err.message)}</div>`;
  }
}

// Scan Form
$('btnScan').addEventListener('click', async () => {
  const url = $('scanUrl').value.trim();
  if (!url) {
    toast('Vui lòng dán URL biểu mẫu trước khi quét.', 'warn');
    return;
  }
  const btn = $('btnScan');
  btn.disabled = true;
  btn.textContent = 'Đang quét form...';
  try {
    const res = await api('/api/scan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        url,
        name: $('scanName').value.trim(),
        settle_ms: Number($('scanSettle').value) || 1500,
        headless: !$('scanHeaded').checked,
      }),
    });
    toast(`Đã quét xong ${res.schema.fields.length} trường và lưu vào schemas\\${res.file}`, 'success');
    $('scanUrl').value = '';
    $('scanName').value = '';
    state.selectedSchema = res.file;
    localStorage.setItem('af_schema', res.file);
    await loadOverview();
    switchTab('map');
  } catch (err) {
    toast(err.message, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = 'Quét form ngay';
  }
});

// Upload Data
const dropzone = $('dropzone');
const fileInput = $('fileInput');
dropzone.addEventListener('click', () => fileInput.click());
dropzone.addEventListener('dragover', (e) => { e.preventDefault(); dropzone.classList.add('dragover'); });
dropzone.addEventListener('dragleave', () => dropzone.classList.remove('dragover'));
dropzone.addEventListener('drop', (e) => {
  e.preventDefault();
  dropzone.classList.remove('dragover');
  if (e.dataTransfer.files?.length) uploadFile(e.dataTransfer.files[0]);
});
fileInput.addEventListener('change', () => {
  if (fileInput.files?.length) uploadFile(fileInput.files[0]);
  fileInput.value = '';
});

async function uploadFile(file) {
  const fd = new FormData();
  fd.append('file', file);
  fd.append('overwrite', $('uploadOverwrite').checked ? 'true' : 'false');
  try {
    const res = await api('/api/data/upload', { method: 'POST', body: fd });
    toast(`Đã tải lên ${res.name} (${res.rows_count} dòng, ${res.columns.length} cột).`, 'success');
    state.selectedData = res.name;
    localStorage.setItem('af_data', res.name);
    await loadOverview();
  } catch (err) {
    toast(err.message, 'error');
  }
}

// =========================================================================
// TAB 2: Visual Mapper
// =========================================================================
async function loadMappingView(forceAuto = false) {
  const wrap = $('mapTableWrap');
  if (!state.selectedSchema || !state.selectedData) {
    wrap.innerHTML = '<div class="empty-state">Vui lòng chọn cả <strong>Form (Schema)</strong> và <strong>Dữ liệu</strong> ở thanh trên cùng.</div>';
    return;
  }
  try {
    let res;
    if (forceAuto) {
      res = await api('/api/map/auto', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          schema_file: state.selectedSchema,
          data_file: state.selectedData,
          sheet: state.selectedSheet || null,
          threshold: Number($('mapThreshold').value) || 60,
          keep_manual: false,
        }),
      });
      state.mappingDirty = true;
      $('mapUnsavedAlert').style.display = 'block';
    } else {
      res = await api('/api/map/validate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          schema_file: state.selectedSchema,
          data_file: state.selectedData,
          sheet: state.selectedSheet || null,
        }),
      });
      // Nếu chưa ghép trường nào, tự động gọi auto_map gợi ý cho tiện
      const anyMapped = res.fields.some((f) => f.mapping.column || f.mapping.constant !== null);
      if (!anyMapped) {
        res = await api('/api/map/auto', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            schema_file: state.selectedSchema,
            data_file: state.selectedData,
            sheet: state.selectedSheet || null,
            threshold: Number($('mapThreshold').value) || 60,
            keep_manual: true,
          }),
        });
        state.mappingDirty = true;
        $('mapUnsavedAlert').style.display = 'block';
      } else {
        state.mappingDirty = false;
        $('mapUnsavedAlert').style.display = 'none';
      }
    }

    state.mappingFields = res.fields;
    state.mappingColumns = res.columns;
    state.sampleRow = res.sample_row || {};
    $('mapSubtitle').textContent = `${state.selectedSchema} (${res.fields.length} câu hỏi) ↔ ${state.selectedData} (${res.columns.length} cột, ${res.total_rows} dòng)`;
    renderMappingTable();
    renderIssues(res.issues, res.error_count, res.warning_count);
  } catch (err) {
    wrap.innerHTML = `<div class="alert alert-danger" style="margin:12px;">${escHtml(err.message)}</div>`;
  }
}

function renderMappingTable() {
  const wrap = $('mapTableWrap');
  const cols = state.mappingColumns;
  const rowsHtml = state.mappingFields.map((f, idx) => {
    const m = f.mapping;
    const isConst = m.constant !== null && m.constant !== undefined;
    const modeVal = isConst ? '__CONST__' : (m.column || '');
    let badgeHtml = '<span class="badge badge-gray">Chưa ghép</span>';
    if (isConst) {
      badgeHtml = '<span class="badge badge-blue">Hằng số</span>';
    } else if (m.column) {
      if (m.source === 'manual' || m.score >= 80) {
        badgeHtml = `<span class="badge badge-green">${m.source === 'manual' ? 'Thủ công' : `${Math.round(m.score)}đ`}</span>`;
      } else {
        badgeHtml = `<span class="badge badge-yellow">Kiểm tra (${Math.round(m.score)}đ)</span>`;
      }
    } else if (f.required) {
      badgeHtml = '<span class="badge badge-red">Thiếu bắt buộc</span>';
    }

    const sampleVal = isConst ? m.constant : (m.column ? (state.sampleRow[m.column] ?? '') : '');
    const optHint = f.options?.length
      ? `<div class="hint" style="margin-top:3px;">Lựa chọn: ${escHtml(f.options.slice(0, 6).join(' | '))}${f.options.length > 6 ? ' …' : ''}</div>`
      : '';

    const optionsHtml = [
      `<option value="">-- Không ghép --</option>`,
      `<option value="__CONST__" ${isConst ? 'selected' : ''}>= Nhập giá trị cố định (hằng số)</option>`,
      ...cols.map((c) => `<option value="${escHtml(c)}" ${!isConst && m.column === c ? 'selected' : ''}>${escHtml(c)}</option>`),
    ].join('');

    return `
      <tr>
        <td class="mono" style="color:var(--text-muted);">${idx + 1}</td>
        <td>
          <strong>${escHtml(f.label)}</strong>${f.required ? '<span class="req-star" title="Bắt buộc">*</span>' : ''}
          <div><span class="badge badge-gray">${escHtml(f.type)}</span></div>
          ${optHint}
        </td>
        <td>
          <div class="map-control">
            <select data-field-key="${escHtml(f.key)}" class="map-select">${optionsHtml}</select>
            <input type="text" data-field-key="${escHtml(f.key)}" class="map-const-input"
                   placeholder="Nhập giá trị..." value="${escHtml(isConst ? m.constant : '')}"
                   style="display:${isConst ? 'block' : 'none'};" />
          </div>
          ${!m.column && !isConst && m.suggestion ? `<div class="hint">Gợi ý gần nhất: ${escHtml(m.suggestion)}</div>` : ''}
        </td>
        <td>${badgeHtml}</td>
        <td class="mono" style="font-size:12px; max-width:240px; word-break:break-word;">${escHtml(String(sampleVal).slice(0, 80))}</td>
      </tr>`;
  }).join('');

  wrap.innerHTML = `
    <table>
      <thead>
        <tr><th>#</th><th>Câu hỏi / Trường form</th><th>Cột dữ liệu hoặc hằng số</th><th>Trạng thái</th><th>Mẫu (dòng 1)</th></tr>
      </thead>
      <tbody>${rowsHtml}</tbody>
    </table>`;

  wrap.querySelectorAll('.map-select').forEach((sel) => {
    sel.addEventListener('change', (e) => {
      const key = e.target.dataset.fieldKey;
      const val = e.target.value;
      const f = state.mappingFields.find((x) => x.key === key);
      if (!f) return;
      if (val === '__CONST__') {
        f.mapping = { column: null, constant: f.mapping.constant || '', score: 100, suggestion: null, source: 'manual' };
      } else if (val === '') {
        f.mapping = { column: null, constant: null, score: 0, suggestion: f.mapping.suggestion, source: 'none' };
      } else {
        // Mỗi cột chỉ gán một trường giống CLI
        state.mappingFields.forEach((other) => {
          if (other.key !== key && other.mapping.column === val) {
            other.mapping = { column: null, constant: null, score: 0, suggestion: null, source: 'none' };
          }
        });
        f.mapping = { column: val, constant: null, score: 100, suggestion: null, source: 'manual' };
      }
      state.mappingDirty = true;
      $('mapUnsavedAlert').style.display = 'block';
      renderMappingTable();
    });
  });

  wrap.querySelectorAll('.map-const-input').forEach((inp) => {
    inp.addEventListener('input', (e) => {
      const key = e.target.dataset.fieldKey;
      const f = state.mappingFields.find((x) => x.key === key);
      if (!f) return;
      f.mapping.constant = e.target.value;
      f.mapping.source = 'manual';
      state.mappingDirty = true;
      $('mapUnsavedAlert').style.display = 'block';
      // Cập nhật nhanh ô mẫu dòng 1 ở cùng hàng
      const sampleCell = e.target.closest('tr').lastElementChild;
      if (sampleCell) sampleCell.textContent = e.target.value.slice(0, 80);
    });
  });
}

function collectMappingPayload() {
  const out = {};
  state.mappingFields.forEach((f) => { out[f.key] = f.mapping; });
  return out;
}

function renderIssues(issues, errCount, warnCount) {
  const sum = $('issuesSummary');
  const wrap = $('issuesWrap');
  sum.innerHTML = `
    <span class="badge ${errCount ? 'badge-red' : 'badge-green'}">${errCount} lỗi</span>
    <span class="badge ${warnCount ? 'badge-yellow' : 'badge-gray'}">${warnCount} cảnh báo</span>`;
  if (!issues || !issues.length) {
    wrap.innerHTML = '<div class="alert alert-success" style="margin:12px;">✔ Dữ liệu hợp lệ, không phát hiện lỗi hay cảnh báo nào!</div>';
    return;
  }
  const datalists = [];
  const rows = issues.slice(0, 100).map((i, idx) => {
    let fixHtml = '<span class="hint">Sửa ở bảng ghép phía trên</span>';
    if (i.row > 0 && i.column) {
      const listId = i.options && i.options.length ? `dl-issue-${idx}` : '';
      if (listId) {
        datalists.push(`<datalist id="${listId}">${i.options.map((o) => `<option value="${escHtml(o)}"></option>`).join('')}</datalist>`);
      }
      fixHtml = `
        <div class="inline-fix">
          <input type="text" class="quick-fix-input" id="qfix-${idx}"
                 value="${escHtml(i.current_value || '')}"
                 ${listId ? `list="${listId}"` : ''}
                 placeholder="${i.options?.length ? 'Chọn hoặc nhập giá trị...' : 'Nhập giá trị mới...'}"
                 data-row="${i.row}" data-col="${escHtml(i.column)}" />
          <button class="btn btn-primary btn-sm quick-fix-btn" data-idx="${idx}" data-row="${i.row}" data-col="${escHtml(i.column)}">Lưu ô</button>
          <button class="btn btn-sm" onclick="openEditRowModal(${i.row})" title="Mở sửa toàn bộ dòng ${i.row}">Cả dòng</button>
        </div>`;
    }
    return `
      <tr>
        <td><span class="badge ${i.severity === 'error' ? 'badge-red' : 'badge-yellow'}">${i.severity === 'error' ? 'LỖI' : 'CẢNH BÁO'}</span></td>
        <td class="mono">${i.row ? `Dòng ${i.row}` : 'Cấu hình'}</td>
        <td>
          <strong>${escHtml(i.field_label || i.field_key)}</strong>
          ${i.column ? `<div class="hint">Cột: <code>${escHtml(i.column)}</code></div>` : ''}
        </td>
        <td>${escHtml(i.message)}</td>
        <td>${fixHtml}</td>
      </tr>`;
  }).join('');

  wrap.innerHTML = `
    ${datalists.join('')}
    <table>
      <thead><tr><th>Mức độ</th><th>Vị trí</th><th>Trường / Cột</th><th>Nội dung lỗi</th><th>Sửa nhanh trực tiếp</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;

  wrap.querySelectorAll('.quick-fix-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const inp = $(`qfix-${btn.dataset.idx}`);
      if (inp) saveQuickCell(Number(btn.dataset.row), btn.dataset.col, inp.value, btn);
    });
  });

  wrap.querySelectorAll('.quick-fix-input').forEach((inp) => {
    inp.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        const btn = inp.nextElementSibling;
        saveQuickCell(Number(inp.dataset.row), inp.dataset.col, inp.value, btn);
      }
    });
  });
}

async function saveQuickCell(rowNum, column, value, btn) {
  if (!state.selectedData) return;
  const oldText = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = 'Đang lưu...'; }
  try {
    await api('/api/data/update-cell', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        file: state.selectedData,
        sheet: state.selectedSheet || null,
        row: rowNum,
        column,
        value,
      }),
    });
    toast(`Đã lưu dòng ${rowNum} · cột "${column}".`, 'success');
    await revalidateAfterDataEdit();
  } catch (err) {
    toast(err.message, 'error');
    if (btn) { btn.disabled = false; btn.textContent = oldText; }
  }
}

async function revalidateAfterDataEdit() {
  await loadDataPreview();
  const activeTab = document.querySelector('.tab-btn.active')?.dataset.tab;
  if (state.selectedSchema && state.selectedData) {
    try {
      const res = await api('/api/map/validate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          schema_file: state.selectedSchema,
          data_file: state.selectedData,
          sheet: state.selectedSheet || null,
          mapping: state.mappingFields.length ? collectMappingPayload() : null,
        }),
      });
      if (res.sample_row) state.sampleRow = res.sample_row;
      if (state.mappingFields.length) {
        renderMappingTable();
        renderIssues(res.issues, res.error_count, res.warning_count);
      }
    } catch (_) {}
  }
  if (activeTab === 'run') refreshRunPreview();
  if (activeTab === 'monitor') loadStateView();
}

let editingRowNumber = 0;

async function openEditRowModal(rowNum) {
  if (!state.selectedData) {
    toast('Chưa chọn tệp dữ liệu.', 'warn');
    return;
  }
  try {
    const qs = new URLSearchParams({ file: state.selectedData, row: String(rowNum) });
    if (state.selectedSheet) qs.set('sheet', state.selectedSheet);
    const res = await api(`/api/data/row?${qs}`);
    editingRowNumber = rowNum;
    $('editRowTitle').textContent = `Sửa dữ liệu — ${res.file} (Dòng ${rowNum})`;
    $('editRowFields').innerHTML = res.columns.map((col, i) => `
      <div class="field-group">
        <label for="edit-col-${i}">${escHtml(col)}</label>
        <input type="text" id="edit-col-${i}" data-col="${escHtml(col)}" value="${escHtml(res.values[col] ?? '')}" />
      </div>`).join('');
    openModal('editRowModal');
  } catch (err) {
    toast(err.message, 'error');
  }
}
window.openEditRowModal = openEditRowModal;

$('btnSaveEditRow').addEventListener('click', async () => {
  if (!state.selectedData || !editingRowNumber) return;
  const values = {};
  $('editRowFields').querySelectorAll('input[data-col]').forEach((inp) => {
    values[inp.dataset.col] = inp.value;
  });
  const btn = $('btnSaveEditRow');
  btn.disabled = true;
  btn.textContent = 'Đang lưu...';
  try {
    await api('/api/data/update-row', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        file: state.selectedData,
        sheet: state.selectedSheet || null,
        row: editingRowNumber,
        values,
      }),
    });
    closeModal('editRowModal');
    toast(`Đã cập nhật toàn bộ dòng ${editingRowNumber} trong ${state.selectedData}.`, 'success');
    await revalidateAfterDataEdit();
  } catch (err) {
    toast(err.message, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = 'Lưu thay đổi';
  }
});

$('btnAutoMap').addEventListener('click', () => loadMappingView(true));

$('btnValidateMap').addEventListener('click', async () => {
  if (!state.selectedSchema || !state.selectedData) return;
  try {
    const res = await api('/api/map/validate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        schema_file: state.selectedSchema,
        data_file: state.selectedData,
        sheet: state.selectedSheet || null,
        mapping: collectMappingPayload(),
      }),
    });
    renderIssues(res.issues, res.error_count, res.warning_count);
    toast(`Kiểm tra xong: ${res.error_count} lỗi, ${res.warning_count} cảnh báo.`, res.error_count ? 'warn' : 'success');
  } catch (err) {
    toast(err.message, 'error');
  }
});

$('btnSaveMap').addEventListener('click', async () => {
  if (!state.selectedSchema) return;
  try {
    const res = await api('/api/map/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        schema_file: state.selectedSchema,
        mapping: collectMappingPayload(),
      }),
    });
    state.mappingDirty = false;
    $('mapUnsavedAlert').style.display = 'none';
    toast(`Đã lưu ánh xạ (${res.mapped_count} trường) vào ${res.file}.`, 'success');
    loadOverview();
  } catch (err) {
    toast(err.message, 'error');
  }
});

// =========================================================================
// TAB 3: Config & Run
// =========================================================================
function updateModeFields() {
  const mode = $('runMode').value;
  $('fixedDelayWrap').style.display = mode === 'fixed' ? 'flex' : 'none';
  $('jitterMinWrap').style.display = mode === 'fixed' ? 'none' : 'flex';
  $('jitterMaxWrap').style.display = mode === 'fixed' ? 'none' : 'flex';
  if (mode === 'window' && !$('runWindow').value.trim()) {
    $('runWindow').value = '08:00-22:00';
  }
}

$('runMode').addEventListener('change', () => { updateModeFields(); refreshRunPreview(); });
['runDelay', 'runDelayMin', 'runDelayMax', 'runWindow', 'runStartRow', 'runLimit', 'runRetryFailed', 'runHeadless'].forEach((id) => {
  $(id).addEventListener('change', () => refreshRunPreview());
});
$('btnRefreshPreview').addEventListener('click', () => refreshRunPreview());

function buildRunPayload(dryRun = false) {
  const limRaw = $('runLimit').value.trim();
  let limit = limRaw ? Number(limRaw) : null;
  if (dryRun && !limit) limit = 1;
  return {
    schema_file: state.selectedSchema,
    data_file: state.selectedData,
    sheet: state.selectedSheet || null,
    mode: $('runMode').value,
    delay: Number($('runDelay').value) || 60,
    delay_min: Number($('runDelayMin').value) || 45,
    delay_max: Number($('runDelayMax').value) || 180,
    window: $('runWindow').value.trim() || null,
    headless: $('runHeadless').checked,
    dry_run: dryRun,
    retries: Number($('runRetries').value) || 3,
    retry_failed: $('runRetryFailed').checked,
    start_row: Number($('runStartRow').value) || 1,
    limit,
    reset: false,
    type_delay_min: Number($('runTypeMin').value) || 20,
    type_delay_max: Number($('runTypeMax').value) || 80,
    channel: $('runChannel').value || null,
    force: $('runForce').checked,
  };
}

let lastRunPreview = null;

async function refreshRunPreview() {
  const box = $('runPreviewBox');
  if (!state.selectedSchema || !state.selectedData) {
    box.innerHTML = '<div class="empty-state">Chọn Schema và Dữ liệu ở thanh trên cùng trước.</div>';
    return;
  }
  try {
    const res = await api('/api/run/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(buildRunPayload(false)),
    });
    lastRunPreview = res;
    const errAlert = res.error_count > 0
      ? `<div class="alert alert-danger">Có <strong>${res.error_count} lỗi dữ liệu bắt buộc</strong>. Hãy quay lại Bước 2 kiểm tra hoặc bật <code>--force</code>.</div>`
      : (res.warning_count > 0
        ? `<div class="alert alert-warn">Có ${res.warning_count} cảnh báo dữ liệu (vẫn chạy được).</div>`
        : '<div class="alert alert-success">✔ Dữ liệu và cấu hình sẵn sàng.</div>');

    const zeroAlert = res.todo_count === 0
      ? `<div class="alert alert-info">Tất cả dòng đã hoàn thành (hoặc bị lọc). Bật <strong>Chạy lại các dòng FAILED</strong> hoặc Reset trạng thái ở Bước 4 nếu muốn chạy lại.</div>`
      : '';

    box.innerHTML = `
      ${errAlert}
      ${zeroAlert}
      <div class="summary-kv">
        <div class="k">Biểu mẫu</div><div class="v">${escHtml(res.form_title)}</div>
        <div class="k">Số dòng sẽ chạy</div><div class="v" style="color:var(--primary); font-size:16px;">${res.todo_count} / ${res.total_data_rows} dòng</div>
        <div class="k">Trạng thái trước đó</div><div class="v">✓ ${res.counts.SUCCESS} xong · ✖ ${res.counts.FAILED} lỗi · ⏳ ${res.counts.PENDING} chờ</div>
        <div class="k">Thời gian dự kiến</div><div class="v">${fmtDurationHuman(res.estimated_seconds)}</div>
        <div class="k">Tóm tắt cấu hình</div><div class="v" style="font-weight:500;">${escHtml(res.cfg_text)}</div>
      </div>`;
  } catch (err) {
    lastRunPreview = null;
    box.innerHTML = `<div class="alert alert-danger">${escHtml(err.message)}</div>`;
  }
}

async function startJob(dryRun) {
  try {
    const payload = buildRunPayload(dryRun);
    await api('/api/run/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    toast(dryRun ? 'Đã bắt đầu chạy thử (Dry-run).' : 'Đã bắt đầu gửi biểu mẫu thật!', 'success');
    closeModal('confirmModal');
    switchTab('monitor');
  } catch (err) {
    toast(err.message, 'error');
  }
}

$('btnDryRun').addEventListener('click', () => startJob(true));

$('btnRealRun').addEventListener('click', async () => {
  await refreshRunPreview();
  if (!lastRunPreview) return;
  if (lastRunPreview.todo_count === 0) {
    toast('Không còn dòng nào cần chạy.', 'warn');
    return;
  }
  $('confirmBody').innerHTML = `
    <div class="alert alert-warn">
      <strong>Cảnh báo:</strong> Hành động này sẽ <strong>BẤM GỬI THẬT</strong> dữ liệu lên biểu mẫu đích. Bạn vẫn có thể bấm <strong>Dừng an toàn</strong> bất cứ lúc nào.
    </div>
    <div class="summary-kv">
      <div class="k">Biểu mẫu</div><div class="v">${escHtml(lastRunPreview.form_title)}</div>
      <div class="k">Dữ liệu</div><div class="v">${escHtml(state.selectedData)}</div>
      <div class="k">Số dòng gửi</div><div class="v" style="color:var(--danger);">${lastRunPreview.todo_count} dòng</div>
      <div class="k">Ước tính</div><div class="v">${fmtDurationHuman(lastRunPreview.estimated_seconds)}</div>
      <div class="k">Cấu hình</div><div class="v">${escHtml(lastRunPreview.cfg_text)}</div>
    </div>`;
  openModal('confirmModal');
});

$('btnConfirmRealRun').addEventListener('click', () => startJob(false));

// =========================================================================
// TAB 4: Monitor (SSE), State & Screenshots
// =========================================================================
function connectSSE() {
  if (state.sse) state.sse.close();
  const es = new EventSource('/api/run/stream');
  es.onmessage = (ev) => {
    try {
      const snap = JSON.parse(ev.data);
      applyJobSnapshot(snap);
    } catch (_) {}
  };
  es.onerror = () => {
    // EventSource tự động kết nối lại
  };
  state.sse = es;
}

function applyJobSnapshot(snap) {
  state.lastJobSnap = snap;
  const st = snap.stats || {};
  const running = !!snap.running;
  const dry = !!snap.dry_run;
  renderProjectsPanel();
  if (running && snap.form_url) updateOpenFormButton(snap.form_url);

  // Top live pill
  const pill = $('livePill');
  pill.className = 'live-pill' + (running ? (dry ? ' dry' : ' running') : '');
  if (running) {
    $('livePillText').textContent = `${dry ? 'Dry-run' : 'Đang chạy'} ${st.done || 0}/${st.total || 0}`;
  } else if (snap.status === 'completed') {
    $('livePillText').textContent = 'Hoàn tất';
  } else if (snap.status === 'stopped') {
    $('livePillText').textContent = 'Đã dừng';
  } else if (snap.status === 'error') {
    $('livePillText').textContent = 'Gặp lỗi';
  } else {
    $('livePillText').textContent = 'Sẵn sàng';
  }

  // Monitor header & buttons (Dừng an toàn <-> Tiếp tục chạy)
  const stopBtn = $('btnStopJob');
  if (running) {
    stopBtn.dataset.mode = 'stop';
    stopBtn.disabled = false;
    stopBtn.className = 'btn btn-danger';
    stopBtn.textContent = 'Dừng an toàn';
  } else if (snap.can_resume) {
    stopBtn.dataset.mode = 'resume';
    stopBtn.disabled = false;
    stopBtn.className = 'btn btn-success';
    stopBtn.textContent = '▶ Tiếp tục chạy';
  } else {
    stopBtn.dataset.mode = 'stop';
    stopBtn.disabled = true;
    stopBtn.className = 'btn btn-danger';
    stopBtn.textContent = 'Dừng an toàn';
  }
  $('btnDryRun').disabled = running;
  $('btnRealRun').disabled = running;

  const modeBadge = dry ? 'DRY-RUN (không bấm Gửi)' : 'GỬI THẬT';
  $('monTitle').textContent = snap.form_title
    ? `${snap.form_title} — ${modeBadge}`
    : 'Trạng thái tiến trình';
  $('monSub').textContent = snap.summary || snap.cfg_text || 'Chưa có phiên chạy nào trong lúc này.';

  // Metrics
  const total = st.total || 0;
  const done = st.done || 0;
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
  $('statProgress').textContent = `${done} / ${total} (${pct}%)`;
  $('statSuccess').textContent = String(st.success || 0);
  $('statFailed').textContent = String(st.failed || 0);

  if (running && st.countdown > 0) {
    $('statCountdown').textContent = `Nghỉ ${fmtSecs(st.countdown)}`;
  } else if (running && st.eta > 0) {
    $('statCountdown').textContent = `Còn ~${fmtSecs(st.eta)}`;
  } else {
    $('statCountdown').textContent = '--:--';
  }

  $('monPhase').textContent = (st.phase || 'Sẵn sàng') + (st.current_row ? ` (dòng ${st.current_row})` : '');
  $('monElapsed').textContent = `Đã chạy: ${fmtSecs(st.elapsed || 0)}`;

  const bar = $('monProgressBar');
  bar.style.width = `${pct}%`;
  bar.className = 'progress-fill' + (dry ? ' dry' : '');

  // Console logs
  const logs = st.logs || [];
  if (logs.length) {
    const con = $('monConsole');
    const nearBottom = con.scrollHeight - con.scrollTop - con.clientHeight < 40;
    con.innerHTML = logs.map((l) => {
      const cls = l.style ? `log-${l.style}` : '';
      return `<div class="log-line"><span class="log-time">${escHtml(l.time)}</span><span class="${cls}">${escHtml(l.message)}</span></div>`;
    }).join('');
    if (nearBottom) con.scrollTop = con.scrollHeight;
  }

  // Recent screenshots during job
  const shots = snap.recent_screenshots || [];
  const recWrap = $('recentShotsWrap');
  if (shots.length) {
    recWrap.style.display = 'block';
    $('recentShotsGrid').innerHTML = shots.map(renderShotCard).join('');
  } else {
    recWrap.style.display = 'none';
  }

  // Khi tiến trình vừa kết thúc → tự làm mới bảng state & thư viện ảnh
  if (state.lastJobRunning && !running) {
    loadOverview();
    loadStateView();
    loadAllScreenshots();
  }
  state.lastJobRunning = running;
}

function renderShotCard(item) {
  return `
    <div class="shot-card" onclick="openLightbox('${escHtml(item.url)}', '${escHtml(item.name)}')">
      <img src="${escHtml(item.url)}" loading="lazy" alt="${escHtml(item.name)}" />
      <div class="shot-caption">
        <div><strong>${escHtml(item.name)}</strong></div>
        <div>${escHtml((item.modified || '').replace('T', ' '))}</div>
      </div>
    </div>`;
}

async function resumePausedJob() {
  const stopBtn = $('btnStopJob');
  stopBtn.disabled = true;
  stopBtn.textContent = 'Đang tiếp tục...';
  try {
    await api('/api/run/resume', { method: 'POST' });
    toast('Đã tiếp tục chạy từ dòng chưa xong!', 'success');
    switchTab('monitor');
  } catch (err) {
    toast(err.message, 'error');
    stopBtn.disabled = false;
    stopBtn.textContent = '▶ Tiếp tục chạy';
  }
}
window.resumePausedJob = resumePausedJob;

$('btnStopJob').addEventListener('click', async () => {
  const stopBtn = $('btnStopJob');
  if (stopBtn.dataset.mode === 'resume') {
    await resumePausedJob();
    return;
  }
  try {
    const res = await api('/api/run/stop', { method: 'POST' });
    toast(res.message || 'Đã gửi lệnh dừng an toàn.', 'warn');
  } catch (err) {
    toast(err.message, 'error');
  }
});

async function loadStateView() {
  const wrap = $('stateTableWrap');
  if (!state.selectedSchema) {
    wrap.innerHTML = '<div class="empty-state">Chọn một Schema để xem trạng thái các dòng.</div>';
    return;
  }
  try {
    const qs = new URLSearchParams({ schema_file: state.selectedSchema });
    if (state.selectedData) qs.set('data_file', state.selectedData);
    if (state.selectedSheet) qs.set('sheet', state.selectedSheet);
    const res = await api(`/api/state?${qs}`);
    state.stateRows = res.rows || [];
    $('stateSubtitle').textContent = `Tệp trạng thái: state\\${res.state_file} ${res.exists ? '' : '(chưa tạo — chưa chạy thật lần nào)'}`;
    const c = res.counts || { SUCCESS: 0, FAILED: 0, PENDING: 0 };
    $('stateCountsBar').innerHTML = `
      <span class="badge badge-green">Thành công: ${c.SUCCESS}</span>
      <span class="badge badge-red">Thất bại: ${c.FAILED}</span>
      <span class="badge badge-gray">Chờ chạy: ${c.PENDING}</span>`;
    renderStateTable();
  } catch (err) {
    wrap.innerHTML = `<div class="alert alert-danger" style="margin:12px;">${escHtml(err.message)}</div>`;
  }
}

function renderStateTable() {
  const wrap = $('stateTableWrap');
  const filter = $('stateFilter').value;
  const rows = state.stateRows.filter((r) => filter === 'ALL' || r.status === filter);
  if (!rows.length) {
    wrap.innerHTML = '<div class="empty-state">Không có dòng nào phù hợp bộ lọc.</div>';
    return;
  }
  const htmlRows = rows.map((r) => {
    const badge = r.status === 'SUCCESS'
      ? '<span class="badge badge-green">SUCCESS</span>'
      : (r.status === 'FAILED'
        ? '<span class="badge badge-red">FAILED</span>'
        : '<span class="badge badge-gray">PENDING</span>');
    const shotBtn = r.screenshot_url
      ? `<button class="btn btn-sm" onclick="openLightbox('${escHtml(r.screenshot_url)}', '${escHtml(r.screenshot)}')">Xem ảnh</button>`
      : '';
    const editBtn = state.selectedData && r.index > 0
      ? `<button class="btn btn-sm" onclick="openEditRowModal(${r.index})">Sửa dòng</button>`
      : '';
    return `
      <tr>
        <td class="mono">${r.index}</td>
        <td>${badge}</td>
        <td style="max-width:260px;">${escHtml(r.preview || '-')}</td>
        <td class="mono">${r.attempts || '-'}</td>
        <td class="mono">${r.duration ? `${r.duration}s` : '-'}</td>
        <td class="mono" style="font-size:12px;">${escHtml((r.timestamp || '').replace('T', ' '))}</td>
        <td style="color:var(--danger); max-width:300px; word-break:break-word;">${escHtml(r.error || '')}</td>
        <td><div class="btn-group">${editBtn}${shotBtn}</div></td>
      </tr>`;
  }).join('');

  wrap.innerHTML = `
    <table>
      <thead><tr><th>Dòng</th><th>Trạng thái</th><th>Dữ liệu tóm tắt</th><th>Lần thử</th><th>Thời gian</th><th>Lúc</th><th>Ghi chú lỗi</th><th>Thao tác</th></tr></thead>
      <tbody>${htmlRows}</tbody>
    </table>`;
}

$('stateFilter').addEventListener('change', renderStateTable);
$('btnReloadState').addEventListener('click', loadStateView);

$('btnQuickRetryFailed').addEventListener('click', () => {
  $('runRetryFailed').checked = true;
  switchTab('run');
  refreshRunPreview();
  toast('Đã bật tùy chọn "Chạy lại cả các dòng FAILED". Kiểm tra rồi bấm Chạy thật.', 'info');
});

$('btnResetState').addEventListener('click', async () => {
  if (!state.selectedSchema) return;
  if (!confirm(`Xóa toàn bộ lịch sử trạng thái của ${state.selectedSchema}?\nCẢNH BÁO: Nếu chạy lại sẽ gửi trùng các dòng đã thành công trước đó!`)) {
    return;
  }
  try {
    await api('/api/state/reset', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ schema_file: state.selectedSchema }),
    });
    toast('Đã reset trạng thái về 0.', 'warn');
    loadStateView();
    loadOverview();
  } catch (err) {
    toast(err.message, 'error');
  }
});

async function loadAllScreenshots() {
  const grid = $('allShotsGrid');
  try {
    const res = await api('/api/screenshots');
    const items = res.items || [];
    if (!items.length) {
      grid.innerHTML = '<div class="empty-state">Chưa có ảnh chụp nào trong thư mục <code>screenshots\\</code>.</div>';
      return;
    }
    grid.innerHTML = items.map(renderShotCard).join('');
  } catch (err) {
    grid.innerHTML = `<div class="alert alert-danger">${escHtml(err.message)}</div>`;
  }
}

$('btnReloadShots').addEventListener('click', loadAllScreenshots);

function updateOpenFormButton(overrideUrl = '') {
  const btn = $('btnOpenActiveForm');
  if (!btn) return;
  const sc = state.schemas.find((s) => s.name === state.selectedSchema);
  const url = overrideUrl || sc?.url || '';
  if (url && /^https?:\/\//i.test(url)) {
    btn.href = url;
    btn.style.display = 'inline-flex';
  } else {
    btn.style.display = 'none';
  }
}

function selectProject(schemaFile, dataFile, targetTab = 'monitor') {
  if (schemaFile) {
    state.selectedSchema = schemaFile;
    localStorage.setItem('af_schema', schemaFile);
    $('ctxSchema').value = schemaFile;
  }
  if (dataFile && state.dataFiles.some((d) => d.name === dataFile)) {
    state.selectedData = dataFile;
    localStorage.setItem('af_data', dataFile);
    $('ctxData').value = dataFile;
    updateSheetSelector();
  }
  renderSchemaList();
  renderDataList();
  renderProjectsPanel();
  updateOpenFormButton();
  loadDataPreview();
  switchTab(targetTab);
}
window.selectProject = selectProject;

function renderProjectsPanel() {
  const grid = $('projectsGrid');
  const filter = $('projectsFilter')?.value || 'ALL';
  const liveSnap = state.lastJobSnap;

  // Đồng bộ nhanh trạng thái live / tạm dừng vào danh sách dự án
  const projects = (state.projects || []).map((p) => {
    const isLive = !!(liveSnap && liveSnap.running && liveSnap.schema_file === p.schema_file);
    const isPaused = !!(liveSnap && !liveSnap.running && liveSnap.can_resume && liveSnap.schema_file === p.schema_file);
    return {
      ...p,
      is_running: isLive,
      is_paused: isPaused,
      is_dry_run: isLive && !!liveSnap.dry_run,
      status: isLive ? 'running' : (isPaused ? 'in_progress' : p.status),
      live_stats: isLive ? liveSnap.stats : null,
    };
  });

  const runningCount = projects.filter((p) => p.is_running).length;
  $('projectsCountBadge').textContent = runningCount > 0
    ? `${runningCount} đang chạy · ${projects.length} dự án`
    : `${projects.length} dự án`;

  if (state.projectsCollapsed) {
    grid.style.display = 'none';
    $('btnToggleProjects').textContent = 'Mở rộng';
    return;
  }
  grid.style.display = 'grid';
  $('btnToggleProjects').textContent = 'Thu gọn';

  const visible = projects.filter((p) => {
    if (filter === 'ACTIVE') return ['running', 'in_progress', 'has_failed'].includes(p.status);
    if (filter === 'COMPLETED') return p.status === 'completed';
    return true;
  });

  if (!visible.length) {
    grid.innerHTML = '<div class="empty-state" style="grid-column:1/-1;">Chưa có dự án nào phù hợp bộ lọc. Hãy quét biểu mẫu ở Bước 1 để tạo dự án mới.</div>';
    return;
  }

  grid.innerHTML = visible.map((p) => {
    const selectedCls = p.schema_file === state.selectedSchema ? 'active-selected' : '';
    const c = p.counts || { SUCCESS: 0, FAILED: 0, PENDING: 0 };
    const total = p.total_rows || (c.SUCCESS + c.FAILED + c.PENDING);
    let badge = '<span class="badge badge-gray">Chưa chạy</span>';
    let barCls = '';
    let pct = total > 0 ? Math.min(100, Math.round((c.SUCCESS / total) * 100)) : 0;
    let statLeft = total > 0 ? `Hoàn thành: <strong>${c.SUCCESS}/${total}</strong> (${pct}%)` : 'Chưa gắn dữ liệu';
    let statRight = c.FAILED > 0 ? `<span style="color:var(--danger);font-weight:600;">✖ ${c.FAILED} lỗi</span>` : '';

    if (p.is_running) {
      const ls = p.live_stats || {};
      const lTotal = ls.total || total;
      const lDone = ls.done || 0;
      pct = lTotal > 0 ? Math.min(100, Math.round((lDone / lTotal) * 100)) : 0;
      badge = p.is_dry_run
        ? '<span class="badge badge-yellow">● ĐANG DRY-RUN</span>'
        : '<span class="badge badge-green">● ĐANG CHẠY</span>';
      barCls = p.is_dry_run ? 'amber' : 'green';
      statLeft = `${escHtml(ls.phase || 'Đang chạy')} (${lDone}/${lTotal})`;
      statRight = ls.countdown > 0 ? `<span class="mono">Nghỉ ${fmtSecs(ls.countdown)}</span>` : '';
    } else if (p.is_paused) {
      badge = '<span class="badge badge-yellow">⏸ Đang tạm dừng</span>';
      barCls = 'amber';
    } else if (p.status === 'has_failed') {
      badge = `<span class="badge badge-red">⚠ Có ${c.FAILED} lỗi</span>`;
      barCls = 'red';
    } else if (p.status === 'in_progress') {
      badge = `<span class="badge badge-blue">● Đang chạy dở</span>`;
    } else if (p.status === 'completed') {
      badge = '<span class="badge badge-green">✓ Hoàn tất</span>';
      barCls = 'green';
    }

    const openLink = p.url && /^https?:\/\//i.test(p.url)
      ? `<a class="btn btn-sm" href="${escHtml(p.url)}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">Mở form ↗</a>`
      : '';
    const resumeBtn = p.is_paused
      ? `<button class="btn btn-success btn-sm" onclick="event.stopPropagation(); resumePausedJob()">▶ Tiếp tục</button>`
      : '';
    const delBtn = `<button class="btn btn-sm" style="margin-left:auto; color:var(--danger); border-color:#fecaca;" ${p.is_running ? 'disabled title="Hãy dừng dự án trước khi xóa"' : 'title="Xóa dự án khỏi Dashboard"'} onclick="event.stopPropagation(); openDeleteProjectModal('${escHtml(p.schema_file)}')">Xóa</button>`;

    return `
      <div class="project-card status-${escHtml(p.status)} ${selectedCls}"
           onclick="selectProject('${escHtml(p.schema_file)}', '${escHtml(p.data_file || '')}', 'monitor')">
        <div class="project-head">
          <div class="project-title">${escHtml(p.title || p.schema_file)}</div>
          ${badge}
        </div>
        <div class="project-meta">
          <span>📄 <code>${escHtml(p.schema_file)}</code></span>
          <span>📊 <code>${escHtml(p.data_file || 'chưa chọn dữ liệu')}</code></span>
        </div>
        <div class="mini-progress">
          <div class="mini-progress-fill ${barCls}" style="width:${pct}%;"></div>
        </div>
        <div class="project-stats">
          <span>${statLeft}</span>
          <span>${statRight}</span>
        </div>
        <div class="project-actions">
          ${resumeBtn}
          <button class="btn btn-primary btn-sm" onclick="event.stopPropagation(); selectProject('${escHtml(p.schema_file)}', '${escHtml(p.data_file || '')}', 'monitor')">Xem tiến độ</button>
          <button class="btn btn-sm" onclick="event.stopPropagation(); selectProject('${escHtml(p.schema_file)}', '${escHtml(p.data_file || '')}', 'run')">Cấu hình / Chạy</button>
          ${openLink}
          ${delBtn}
        </div>
      </div>`;
  }).join('');
}

let deletingSchemaFile = '';

function openDeleteProjectModal(schemaFile) {
  const p = (state.projects || []).find((x) => x.schema_file === schemaFile);
  if (!p) return;
  deletingSchemaFile = schemaFile;
  $('deleteProjectBody').innerHTML = `
    <div class="alert alert-danger">
      Bạn có chắc muốn xóa dự án <strong>${escHtml(p.title || p.schema_file)}</strong> khỏi Dashboard và bộ nhớ lưu trữ?
    </div>
    <div class="summary-kv">
      <div class="k">Sẽ xóa tệp schema</div><div class="v"><code>schemas\\${escHtml(p.schema_file)}</code></div>
      <div class="k">Sẽ xóa trạng thái</div><div class="v"><code>state\\${escHtml(p.state_file)}</code> ${p.has_state ? '' : '(chưa có)'}</div>
      <div class="k">Giữ nguyên dữ liệu</div><div class="v" style="color:var(--success);">Tệp trong <code>data\\</code> KHÔNG bị xóa</div>
    </div>`;
  openModal('deleteProjectModal');
}
window.openDeleteProjectModal = openDeleteProjectModal;

$('btnConfirmDeleteProject').addEventListener('click', async () => {
  if (!deletingSchemaFile) return;
  const btn = $('btnConfirmDeleteProject');
  btn.disabled = true;
  btn.textContent = 'Đang xóa...';
  try {
    const res = await api('/api/project/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ schema_file: deletingSchemaFile }),
    });
    closeModal('deleteProjectModal');
    toast(`Đã xóa dự án ${res.schema_file} khỏi Dashboard.`, 'warn');
    if (state.selectedSchema === deletingSchemaFile) {
      state.selectedSchema = '';
      localStorage.removeItem('af_schema');
    }
    deletingSchemaFile = '';
    await loadOverview();
    const activeTab = document.querySelector('.tab-btn.active')?.dataset.tab;
    if (activeTab === 'monitor') loadStateView();
    if (activeTab === 'run') refreshRunPreview();
    if (activeTab === 'map') loadMappingView();
  } catch (err) {
    toast(err.message, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = 'Xác nhận xóa khỏi Dashboard';
  }
});

$('projectsFilter').addEventListener('change', renderProjectsPanel);
$('btnToggleProjects').addEventListener('click', () => {
  state.projectsCollapsed = !state.projectsCollapsed;
  localStorage.setItem('af_proj_collapsed', state.projectsCollapsed ? '1' : '0');
  renderProjectsPanel();
});

// =========================================================================
// Boot
// =========================================================================
updateModeFields();
loadOverview();
connectSSE();
