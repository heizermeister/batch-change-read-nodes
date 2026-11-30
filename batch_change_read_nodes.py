"""
Batch Change Read Nodes
=======================
Single-file Nuke script: a dialog to batch-edit multiple Read nodes at once -
file path, frame range, frame (start at / offset / expression), format, proxy
format, localization, colorspace (native or OCIO/ACES), on-error behaviour
and premultiplied.

Author        : misci
Created       : 2026-11-20   (v1.01 first published to GitHub)
Last updated  : 2026-11-30
Version       : v1.06
Nuke support  : 14.x (PySide2), 15.x / 16.x / 17.x (PySide6); tested on 17.1v2
License       : MIT

Version history
---------------
v1.00  original version (local use, before publication)
v1.01  2026-11-20  first public release
v1.02  review pass (Copilot + Codex): exec() hardening, None-guards,
       all-frames option, localization read live from the knob,
       frame modes (start at / offset / expression), proxy format support
v1.03  2026-11-30  fixes verified against Nuke 17.1v2 headless: frame knob
       written as string, colorspace + localization resolved from the knob's
       live values (native and OCIO formats), Format_Knob set by name,
       on_error / premult / frame-range coverage; E2E 44/44 checks passed
v1.04  2026-11-30  Codex ACES review pass: colorspace label resolution now
       compares every tab field of each live value (robust across OCIO 1.x
       and 2.x / ACES 2.0 field layouts), risky index-based setValue
       fallback removed (reports failure instead), NUKE_TESTED constant
       added, version metadata header + self-updating dialog footer
v1.05  2026-11-30  OCIO setValue fix, verified headless against a real
       ACES 2.0 fn-nuke_studio project (Nuke 17.1v2): setValue() now
       receives the first tab field (canonical key) of OCIO entries instead
       of the full raw string - the raw string made Nuke append it to the
       menu ("Could not find value ... will be appended") plus cascading
       "enumeration index value cannot be converted to int" warnings.
       Internal keys, display labels and OCIO aliases all verified to
       resolve cleanly with no menu pollution.
v1.06  2026-11-30  foldered colorspace picker: the flat colorspace combo in
       the Input Transform section is now a QTreeWidget laid out like the
       native Read node's colorspace menu. OCIO entries are grouped by the
       path stored in each value's second tab field (Display, ACES, Input
       per camera vendor, Utility); entries without a path (the OCIO roles)
       sit under a top-level Roles folder. Verified against a real ACES 2.0
       project in Nuke 17.1v2: all 62 values present, deep selection and
       read-back verified end-to-end in a GUI session.

Notes
-----
- Import is side-effect free: this module only defines helpers and the dialog
  class; nothing opens or changes anything until the dialog is launched.
- Version metadata lives in this docstring AND the constants below so any
  copy of the file can be identified without a diff.
"""

# ---------------------------------------------------------------------------
# Version metadata - keep in sync with the docstring above
# ---------------------------------------------------------------------------
VERSION      = "1.06"
VERSION_TAG  = "v1.06"
CREATED_DATE = "2026-11-20"
LAST_UPDATED = "2026-11-30"
NUKE_MIN     = "14.0"
NUKE_TESTED  = "17.1v2"
AUTHOR       = "misci"
LICENSE      = "MIT"

import os
import re
import nuke

# Handle Qt imports across Nuke versions (Nuke 14 bundles PySide2, Nuke 15+ bundles PySide6)
try:
    from PySide6 import QtWidgets, QtCore, QtGui
except ImportError:
    from PySide2 import QtWidgets, QtCore, QtGui

# The Read node knobs this script may write to.
# (colorspace is handled separately because its value model is OCIO-based.)
# proxy_format is optional: it only exists when a proxy format has been configured.


def get_nuke_formats():
    """Retrieve available project formats formatted for QComboBox."""
    formats = ["-- keep value --"]
    for f in nuke.formats():
        name = f.name() if f.name() else "{}x{}".format(f.width(), f.height())
        formats.append(name)
    return formats


def get_colorspace_options(node):
    """
    Returns (labels, raw_values) from the live colorspace knob on 'node'.

    In OCIO-managed sessions the knob's values are tab-separated OCIO
    descriptions (label, OCIO path, [empty], alias list); in plain sessions
    they are simple names ('default', 'sRGB', ...). The display label is the
    first tab field (or the whole string when there are no tabs). The combo
    box shows these labels; when the user's choice is written back, the first
    tab field is what must be passed to setValue() - see
    _settable_enum_value().
    """
    labels = []
    raws = []
    knob = node.knob('colorspace')
    if knob is None:
        return labels, raws
    try:
        for raw in knob.values():
            s = str(raw)
            label = s.split('\t')[0].strip() or s
            if label not in labels:
                labels.append(label)
                raws.append(s)
    except Exception:
        pass
    return labels, raws


def _settable_enum_value(value):
    """
    Return the value to hand to Knob.setValue() for an enum/list knob.

    In OCIO-managed sessions the knob's values() entries are tab-separated
    OCIO descriptions, e.g.
        'Gamma 2.2 Encoded AP1\\tColorspaces/Utility/...\\t\\taliases,here'
    Nuke's setValue() only matches the FIRST tab field (the canonical key).
    Passing the full raw string makes Nuke append it to the menu list and
    emit "Could not find value ... It will be appended to the menu list"
    plus cascading "enumeration index value cannot be converted to int"
    warnings (verified headless on 17.1v2, ACES 2.0 fn-nuke_studio config).
    Plain (non-tab) values and non-string values pass through unchanged.
    """
    if not isinstance(value, str):
        return value
    return value.split('\t')[0] if '\t' in value else value


def _colorspace_folder_tree(labels, raws):
    """
    Build a nested folder tree from OCIO colorspace values, mirroring how
    Nuke's native Read-node colorspace menu is laid out.

    Each raw value's SECOND tab field is a path such as
    'Colorspaces/Input/Sony/S-Log3 S-Gamut3'. The intermediate path segments
    become folders (Display, ACES, Input, Utility, and vendor sub-folders like
    Sony / ARRI / ITU); the last segment is the leaf. Values whose path is just
    'Colorspaces/<Name>' sit directly under a 'Colorspaces' folder. Values with
    no 'Colorspaces/...' path (the OCIO *roles*: 'scene_linear', 'data', ...)
    are collected under a top-level 'Roles' folder.

    Returns a dict: { folder_name: [child_names...] } where folder_name is the
    path-joined folder (e.g. 'Input/Sony') and child_names are the leaf labels.
    This pure structure is what a QTreeWidget (or any renderer) builds from.
    """
    tree = {}
    for label, raw in zip(labels, raws):
        fields = [f.strip() for f in str(raw).split('\t')]
        path = fields[1] if len(fields) > 1 and fields[1] else ''
        if path.lower().startswith('colorspaces/'):
            segs = [s for s in path.split('/') if s]
            if len(segs) <= 1:
                folder = 'Colorspaces'
            else:
                folder = '/'.join(segs[:-1])
                if not folder.startswith('Colorspaces'):
                    folder = 'Colorspaces/' + folder
        else:
            folder = 'Roles'
        tree.setdefault(folder, [])
        if label not in tree[folder]:
            tree[folder].append(label)
    return tree


def _nested_colorspace_folders(tree):
    """
    Convert the flat {folder_path: [leaf_labels]} mapping from
    _colorspace_folder_tree() into a nested dict suitable for building a
    QTreeWidget:
        {'Input': {'Sony': {'__leaves__': ['S-Log3 S-Gamut3', ...]},
                   '__leaves__': []},
         'Roles': {'__leaves__': ['scene_linear', ...]}}
    The '__leaves__' key holds the direct leaf labels for that folder;
    sibling keys are sub-folders.
    """
    root = {}
    for folder, leaves in tree.items():
        node = root
        for part in folder.split('/'):
            node = node.setdefault(part, {})
        node.setdefault('__leaves__', [])
        for lab in leaves:
            if lab not in node['__leaves__']:
                node['__leaves__'].append(lab)
    return root


def _seq_regex(filename):
    """Build a regex that matches on-disk files belonging to the same sequence as a
    Nuke filename pattern. The frame field (a run of '#', %0Nd/%d, or the longest
    literal digit run) is matched by a digit class of the right width; everything
    else is matched literally. This avoids matching unrelated sequences
    (e.g. 'shot_backup' vs 'shot')."""
    i, n = 0, len(filename)
    parts = []
    has_explicit = False
    while i < n:
        c = filename[i]
        if c == '%':
            if i + 1 < n and filename[i + 1] == 'd':
                parts.append(('F', None))
                has_explicit = True
                i += 2
            elif i + 1 < n and filename[i + 1].isdigit():
                j = i + 1
                while j < n and filename[j].isdigit():
                    j += 1
                if j < n and filename[j] == 'd':
                    parts.append(('F', None))
                    has_explicit = True
                    i = j + 1
                else:
                    parts.append(('L', re.escape(c)))
                    i += 1
            else:
                parts.append(('L', re.escape(c)))
                i += 1
        elif c == '#':
            j = i
            while j < n and filename[j] == '#':
                j += 1
            parts.append(('F', j - i))
            has_explicit = True
            i = j
        elif c.isdigit():
            j = i
            while j < n and filename[j].isdigit():
                j += 1
            parts.append(('D', filename[i:j]))
            i = j
        else:
            parts.append(('L', re.escape(c)))
            i += 1

    longest = None
    if not has_explicit:
        runs = [p[1] for p in parts if p[0] == 'D']
        if runs:
            longest = max(runs, key=len)

    text = []
    widened = False
    for kind, payload in parts:
        if kind == 'F':
            text.append('[0-9]' * payload if payload else '[0-9]+')
        elif kind == 'D':
            if not has_explicit and payload == longest and not widened:
                text.append('[0-9]{' + str(len(payload)) + '}')
                widened = True
            else:
                text.append(payload)
        else:
            text.append(payload)
    return re.compile(''.join(text))


class BatchReadNodesDialog(QtWidgets.QDialog):
    """Batch Properties Edit Dialog matching Nuke's native Read Node layout with custom branding."""

    def __init__(self, selected_reads):
        super(BatchReadNodesDialog, self).__init__()
        self.selected_reads = selected_reads
        self.sample_node = selected_reads[0]
        self.reset_to_orig_range = False
        self.force_disk_refresh = False

        self.setWindowTitle("Batch Change Read Nodes")
        self.setMinimumWidth(660)

        main_layout = QtWidgets.QVBoxLayout(self)

        # --- TOP HEADER DESCRIPTION ---
        header_frame = QtWidgets.QFrame()
        header_frame.setStyleSheet("""
            QFrame {
                background-color: #2b2b2b;
                border: 1px solid #3d3d3d;
                border-radius: 4px;
                padding: 8px;
            }
        """)
        header_layout = QtWidgets.QVBoxLayout(header_frame)
        header_layout.setContentsMargins(6, 6, 6, 6)

        title_label = QtWidgets.QLabel("<b>Batch Change Read Nodes</b>")
        title_label.setStyleSheet("color: #ffcc00; font-size: 13px;")

        desc_label = QtWidgets.QLabel(
            "Quickly modify properties, frame ranges, colorspaces, and localization settings "
            "across multiple selected Read nodes simultaneously while mirroring Nuke's native layout."
        )
        desc_label.setWordWrap(True)
        desc_label.setStyleSheet("color: #cccccc; font-size: 11px;")

        header_layout.addWidget(title_label)
        header_layout.addWidget(desc_label)
        main_layout.addWidget(header_frame)

        # --- TAB WIDGET (READ NODE PROPERTIES) ---
        tab_widget = QtWidgets.QTabWidget()
        read_tab = QtWidgets.QWidget()
        tab_layout = QtWidgets.QFormLayout(read_tab)
        tab_layout.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)

        # 1. Localization Policy (options read live from the sample node so
        #    the labels match Nuke's own dropdown in every version/OCIO setup)
        loc_layout = QtWidgets.QHBoxLayout()
        self.loc_combo = QtWidgets.QComboBox()
        loc_items = ["-- keep value --"]
        loc_knob = self.sample_node.knob('localizationPolicy')
        if loc_knob is not None:
            try:
                for v in loc_knob.values():
                    parts = str(v).split('\t')
                    label = parts[1].strip() if len(parts) > 1 and parts[1].strip() else parts[0].strip()
                    if label not in loc_items:
                        loc_items.append(label)
            except Exception:
                pass
        if len(loc_items) == 1:
            loc_items += ["off", "on", "on demand", "from auto-localize path"]
        self.loc_combo.addItems(loc_items)
        self.btn_update_loc = QtWidgets.QPushButton("Update")
        self.btn_update_loc.clicked.connect(self._update_localization)
        loc_layout.addWidget(self.loc_combo, stretch=2)
        loc_layout.addWidget(self.btn_update_loc)
        tab_layout.addRow("Localization Policy:", loc_layout)

        # 2. Format & Proxy Format
        format_list = get_nuke_formats()

        self.format_combo = QtWidgets.QComboBox()
        self.format_combo.addItems(format_list)
        tab_layout.addRow("Format:", self.format_combo)

        self.proxy_combo = QtWidgets.QComboBox()
        self.proxy_combo.addItems(format_list)
        tab_layout.addRow("Proxy Format:", self.proxy_combo)

        # 3. Frame Range & Handles
        frame_range_layout = QtWidgets.QHBoxLayout()
        self.first_frame_input = QtWidgets.QLineEdit()
        self.first_frame_input.setPlaceholderText("First")

        self.before_combo = QtWidgets.QComboBox()
        self.before_combo.addItems(["-- keep value --", "hold", "loop", "bounce", "black"])

        self.last_frame_input = QtWidgets.QLineEdit()
        self.last_frame_input.setPlaceholderText("Last")

        self.after_combo = QtWidgets.QComboBox()
        self.after_combo.addItems(["-- keep value --", "hold", "loop", "bounce", "black"])

        frame_range_layout.addWidget(self.first_frame_input)
        frame_range_layout.addWidget(self.before_combo)
        frame_range_layout.addWidget(self.last_frame_input)
        frame_range_layout.addWidget(self.after_combo)
        tab_layout.addRow("Frame Range:", frame_range_layout)

        # 4. Frame Row (expression, start at, offset)
        frame_mode_layout = QtWidgets.QHBoxLayout()
        self.frame_mode_combo = QtWidgets.QComboBox()
        self.frame_mode_combo.addItems(["-- keep value --", "expression", "start at", "offset"])

        self.frame_value_input = QtWidgets.QLineEdit()
        self.frame_value_input.setPlaceholderText("Value / Expression")

        self.frame_mode_combo.currentTextChanged.connect(self._on_frame_mode_changed)

        frame_mode_layout.addWidget(self.frame_mode_combo)
        frame_mode_layout.addWidget(self.frame_value_input)
        tab_layout.addRow("Frame:", frame_mode_layout)

        # 5. Original Range, Reset Button, and Refresh Button
        orig_layout = QtWidgets.QHBoxLayout()

        sample_orig_first = "1"
        sample_orig_last = "1"
        try:
            sample_orig_first = str(int(self.sample_node.knob('origfirst').value()))
            sample_orig_last = str(int(self.sample_node.knob('origlast').value()))
        except Exception:
            pass

        self.orig_first_display = QtWidgets.QLineEdit(sample_orig_first)
        self.orig_first_display.setReadOnly(True)
        self.orig_first_display.setMaximumWidth(60)

        self.orig_last_display = QtWidgets.QLineEdit(sample_orig_last)
        self.orig_last_display.setReadOnly(True)
        self.orig_last_display.setMaximumWidth(60)

        self.btn_reset_orig = QtWidgets.QPushButton("Set to Original Frame Range")
        self.btn_reset_orig.setCheckable(True)
        self.btn_reset_orig.toggled.connect(self._toggle_reset_range)

        self.btn_refresh_range = QtWidgets.QPushButton("Refresh Frame Range")
        self.btn_refresh_range.setCheckable(True)
        self.btn_refresh_range.toggled.connect(self._toggle_refresh_range)

        orig_layout.addWidget(self.orig_first_display)
        orig_layout.addWidget(self.orig_last_display)
        orig_layout.addWidget(self.btn_reset_orig)
        orig_layout.addWidget(self.btn_refresh_range)
        tab_layout.addRow("Original Range:", orig_layout)

        # 6. Missing Frames & Reload Button
        missing_layout = QtWidgets.QHBoxLayout()
        self.missing_combo = QtWidgets.QComboBox()
        self.missing_combo.addItems(["-- keep value --", "error", "black", "checkerboard", "nearest frame"])

        self.btn_reload = QtWidgets.QPushButton("reload")
        self.btn_reload.clicked.connect(self._reload_reads)

        missing_layout.addWidget(self.missing_combo, stretch=2)
        missing_layout.addWidget(self.btn_reload)
        tab_layout.addRow("Missing Frames:", missing_layout)

        # 7. Input Transform & Checkboxes
        input_tf_layout = QtWidgets.QHBoxLayout()
        labels, raws = get_colorspace_options(self.sample_node)
        self.cs_mapping = dict(zip(labels, raws))

        # Foldered colorspace picker (mirrors the native Read-node menu).
        # Each OCIO value carries a path in its second tab field
        # (e.g. 'Colorspaces/Input/Sony/S-Log3 S-Gamut3'); we build a tree
        # from it so colorspaces are grouped by Display / ACES /
        # Input/<vendor> / Utility, with the OCIO roles under 'Roles'.
        self.colorspace_tree = QtWidgets.QTreeWidget()
        self.colorspace_tree.setColumnCount(1)
        self.colorspace_tree.setHeaderHidden(True)
        self.colorspace_tree.setMinimumHeight(200)
        keep_item = QtWidgets.QTreeWidgetItem(["-- keep value --"])
        keep_item.setData(0, QtCore.Qt.UserRole, 'keep')
        self.colorspace_tree.addTopLevelItem(keep_item)
        nested = _nested_colorspace_folders(_colorspace_folder_tree(labels, raws))
        for top in sorted(nested, key=lambda k: (k != 'Roles', k)):
            self.colorspace_tree.addTopLevelItem(self._build_folder_item(top, nested[top]))
        self.colorspace_tree.expandAll()
        self.colorspace_tree.setCurrentItem(keep_item)

        self.chk_premult = QtWidgets.QCheckBox("Premultiplied")
        self.chk_raw = QtWidgets.QCheckBox("Raw Data")
        self.chk_auto_alpha = QtWidgets.QCheckBox("Auto Alpha")

        for chk in [self.chk_premult, self.chk_raw, self.chk_auto_alpha]:
            chk.setTristate(True)
            chk.setCheckState(QtCore.Qt.PartiallyChecked)

        self.chk_raw.stateChanged.connect(self._on_raw_toggled)

        input_tf_layout.addWidget(self.colorspace_tree, stretch=2)
        input_tf_layout.addWidget(self.chk_premult)
        input_tf_layout.addWidget(self.chk_raw)
        input_tf_layout.addWidget(self.chk_auto_alpha)
        tab_layout.addRow("Input Transform:", input_tf_layout)

        tab_widget.addTab(read_tab, "Read")
        main_layout.addWidget(tab_widget)

        # --- FOOTER LAYOUT (AUTHOR SIGNATURE & BUTTON BOX) ---
        footer_layout = QtWidgets.QHBoxLayout()

        # Left side: Author credit, version, date, and Nukepedia link
        # Version/date come from the module constants so the footer always
        # matches the metadata header at the top of the file.
        author_info = (
            "<b>Created by:</b> mi sci<br>"
            + "<b>Version:</b> {} (last updated {})<br>".format(VERSION_TAG, LAST_UPDATED)
            + "<b>Nukepedia:</b> <a href='https://www.nukepedia.com/tools/python/ui/' style='color: #66b3ff;'>View on Nukepedia</a>"
        )
        self.credit_label = QtWidgets.QLabel(author_info)
        self.credit_label.setOpenExternalLinks(True)
        self.credit_label.setStyleSheet("color: #888888; font-size: 10px; line-height: 1.2;")
        footer_layout.addWidget(self.credit_label)

        footer_layout.addStretch()

        # Right side: OK / Cancel buttons
        btn_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        btn_box.accepted.connect(self.accept)
        btn_box.rejected.connect(self.reject)
        footer_layout.addWidget(btn_box)

        main_layout.addLayout(footer_layout)

    def _build_folder_item(self, name, children):
        """
        Recursively build a QTreeWidgetItem folder from a
        _nested_colorspace_folders() sub-dict. Sibling keys become child
        folder items; the '__leaves__' list becomes selectable leaf items.
        """
        item = QtWidgets.QTreeWidgetItem([name])
        item.setData(0, QtCore.Qt.UserRole, 'folder')
        subs = {k: v for k, v in children.items() if k != '__leaves__'}
        for sub in sorted(subs):
            item.addChild(self._build_folder_item(sub, subs[sub]))
        for lab in sorted(children.get('__leaves__', [])):
            leaf = QtWidgets.QTreeWidgetItem([lab])
            leaf.setData(0, QtCore.Qt.UserRole, 'leaf')
            item.addChild(leaf)
        return item

    def _current_colorspace_label(self):
        """
        Return the colorspace label the user selected in the tree, or the
        '-- keep value --' sentinel when the keep item (or nothing) is
        selected. Only a leaf selection counts as a real choice.
        """
        it = self.colorspace_tree.currentItem()
        if it is not None and it.data(0, QtCore.Qt.UserRole) == 'leaf':
            return it.text(0)
        return "-- keep value --"

    def _on_raw_toggled(self, state):
        if state == QtCore.Qt.Checked:
            self.colorspace_tree.setEnabled(False)
        else:
            self.colorspace_tree.setEnabled(True)

    def _on_frame_mode_changed(self, mode):
        if mode == "expression":
            self.frame_value_input.setPlaceholderText("e.g. frame+10")
        elif mode in ["start at", "offset"]:
            self.frame_value_input.setPlaceholderText("e.g. 100 or -10")
        else:
            self.frame_value_input.setPlaceholderText("Value / Expression")

    def _toggle_reset_range(self, checked):
        self.reset_to_orig_range = checked
        if checked:
            self.btn_refresh_range.setChecked(False)
            self.first_frame_input.setEnabled(False)
            self.last_frame_input.setEnabled(False)
            self.first_frame_input.clear()
            self.last_frame_input.clear()
        elif not self.force_disk_refresh:
            self.first_frame_input.setEnabled(True)
            self.last_frame_input.setEnabled(True)

    def _toggle_refresh_range(self, checked):
        self.force_disk_refresh = checked
        if checked:
            self.btn_reset_orig.setChecked(False)
            self.first_frame_input.setEnabled(False)
            self.last_frame_input.setEnabled(False)
            self.first_frame_input.clear()
            self.last_frame_input.clear()
        elif not self.reset_to_orig_range:
            self.first_frame_input.setEnabled(True)
            self.last_frame_input.setEnabled(True)

    def _reload_reads(self):
        ok = 0
        for node in self.selected_reads:
            try:
                node.knob('reload').execute()
                ok += 1
            except Exception:
                pass
        print("[Batch Read Nodes] Reloaded {} of {} Read node(s).".format(ok, len(self.selected_reads)))

    def _update_localization(self):
        ok = 0
        for node in self.selected_reads:
            try:
                node.knob('updateLocalization').execute()
                ok += 1
            except Exception:
                pass
        print("[Batch Read Nodes] Updated localization on {} of {} Read node(s).".format(ok, len(self.selected_reads)))

    def _rescan_sequence_from_disk(self, node, errors, node_name):
        """Scan the sequence on disk (exact filename-pattern match) and update 'first' and 'last'."""
        file_knob = node.knob('file')
        if file_knob is None:
            return
        file_path = str(file_knob.value() or '').strip()
        if not file_path:
            return

        dir_path = os.path.dirname(file_path)
        if not dir_path or not os.path.isdir(dir_path):
            return

        try:
            pat = _seq_regex(os.path.basename(file_path))
            frames = []
            for name in os.listdir(dir_path):
                if pat.fullmatch(name):
                    m = re.search(r'\d+', name)
                    if m:
                        frames.append(int(m.group()))
            if frames:
                self._set_int_knob(node, 'first', min(frames), errors, node_name)
                self._set_int_knob(node, 'last', max(frames), errors, node_name)
                return
        except Exception as e:
            errors.append("{}: disk rescan failed: {}".format(node_name, e))
            return

        # Fall back to the stored original range if the disk scan found nothing.
        self._set_int_knob(node, 'first', self._orig_value(node, 'origfirst'), errors, node_name)
        self._set_int_knob(node, 'last', self._orig_value(node, 'origlast'), errors, node_name)

    def _orig_value(self, node, knob_name):
        try:
            k = node.knob(knob_name)
            if k is None:
                return None
            return int(k.value())
        except Exception:
            return None

    def _set_int_knob(self, node, knob_name, value, errors, node_name):
        if value is None:
            return
        self.set_knob(node, knob_name, value, errors, node_name)

    def set_knob(self, node, knob_name, value, errors, node_name):
        """
        Set a knob value defensively.
        - Returns False (and records an error) if the knob does not exist.
        - For enum/list knobs, matches the value against the knob's own list of
          values (case-insensitive fallback) so a display label maps to the real
          Nuke value. Non-enum knobs (int/float/bool) are set directly.
        - Never raises: all failures are recorded in 'errors' and reported by the caller.
        """
        knob = node.knob(knob_name)
        if knob is None:
            errors.append("{}: knob '{}' not found - skipped".format(node_name, knob_name))
            return False
        try:
            try:
                vals = knob.values()
            except Exception:
                vals = None
            if vals:  # only enum/list knobs return a non-empty values()
                if value in vals:
                    pass
                else:
                    matched = None
                    target = str(value).strip().lower()
                    for v in vals:
                        if str(v).strip().lower() == target:
                            matched = v
                            break
                    # Tab-separated options ("key\tlabel"): accept either field.
                    if matched is None:
                        for v in vals:
                            fields = [p.strip() for p in str(v).split('\t')[:2]]
                            if target in (f.lower() for f in fields if f):
                                matched = v
                                break
                    if matched is None:
                        options = [str(v).split('\t')[0] for v in vals]
                        errors.append(
                            "{}: '{}' is not an option for knob '{}' (options: {}) - skipped".format(
                                node_name, value, knob_name, options))
                        return False
                    value = matched
            # OCIO tab entries: setValue() only matches the first (canonical)
            # field of the value - see _settable_enum_value().
            knob.setValue(_settable_enum_value(value))
            return True
        except Exception as e:
            errors.append("{}: failed to set '{}' = '{}': {}".format(node_name, knob_name, value, e))
            return False

    def _set_colorspace(self, node, chosen_label, errors, node_name):
        """
        Set the colorspace knob using the node's own live option list.

        Resolution order: exact raw string -> display label (first tab field)
        -> case-insensitive label match -> OCIO alias match (comma-separated
        alias list in the last tab field). setValue() receives the first tab
        field of the matched entry (the canonical key) - passing the full raw
        string makes Nuke append it to the menu and warn; see
        _settable_enum_value().
        """
        knob = node.knob('colorspace')
        if knob is None:
            errors.append("{}: knob 'colorspace' not found - skipped".format(node_name))
            return False
        try:
            vals = [str(v) for v in knob.values()]
        except Exception:
            vals = []

        raw = None
        target = chosen_label.strip()
        target_l = target.lower()
        if chosen_label in vals:
            raw = chosen_label
        else:
            # The display label can sit in different tab fields depending on
            # the OCIO/ACES config, so compare every field of every value.
            for v in vals:
                if target in [f.strip() for f in v.split('\t')]:
                    raw = v
                    break
        if raw is None:
            for v in vals:
                if target_l in [f.strip().lower() for f in v.split('\t')]:
                    raw = v
                    break
        if raw is None:
            for v in vals:
                parts = v.split('\t')
                if len(parts) > 1:
                    aliases = [a.strip().lower() for a in parts[-1].split(',') if a.strip()]
                    if target_l in aliases:
                        raw = v
                        break
        if raw is None:
            options = [v.split('\t')[0] for v in vals]
            errors.append("{}: colorspace '{}' not found on node (options: {}) - skipped".format(
                node_name, chosen_label, options))
            return False
        try:
            knob.setValue(_settable_enum_value(raw))
            return True
        except Exception as e:
            # No index-based fallback: setValue() rejected a value we already
            # verified exists, so guessing a position in values() would risk
            # setting a *different* colorspace silently.
            errors.append("{}: failed to set colorspace '{}': {}".format(node_name, chosen_label, e))
            return False

    def apply_changes(self):
        errors = []
        ok_nodes = 0

        loc_val = self.loc_combo.currentText()
        fmt_val = self.format_combo.currentText()
        proxy_val = self.proxy_combo.currentText()

        first_str = self.first_frame_input.text().strip()
        last_str = self.last_frame_input.text().strip()

        before_val = self.before_combo.currentText()
        after_val = self.after_combo.currentText()

        frame_mode = self.frame_mode_combo.currentText()
        frame_val_str = self.frame_value_input.text().strip()

        missing_val = self.missing_combo.currentText()
        chosen_label = self._current_colorspace_label()

        for node in self.selected_reads:
            node_name = node.name()
            node_errors_before = len(errors)

            # 1. Localization Policy
            if loc_val != "-- keep value --":
                self.set_knob(node, 'localizationPolicy', loc_val, errors, node_name)

            # 2. Formats (enum knobs - guarded)
            if fmt_val != "-- keep value --":
                self.set_knob(node, 'format', fmt_val, errors, node_name)
            if proxy_val != "-- keep value --":
                # proxy_format only exists when a proxy format is configured
                self.set_knob(node, 'proxy_format', proxy_val, errors, node_name)

            # 3. Frame Range logic
            if self.force_disk_refresh:
                self._rescan_sequence_from_disk(node, errors, node_name)
            elif self.reset_to_orig_range:
                self._set_int_knob(node, 'first', self._orig_value(node, 'origfirst'), errors, node_name)
                self._set_int_knob(node, 'last', self._orig_value(node, 'origlast'), errors, node_name)
            else:
                if first_str:
                    try:
                        self._set_int_knob(node, 'first', int(first_str), errors, node_name)
                    except ValueError:
                        errors.append("{}: 'First' value '{}' is not a number - skipped".format(node_name, first_str))
                if last_str:
                    try:
                        self._set_int_knob(node, 'last', int(last_str), errors, node_name)
                    except ValueError:
                        errors.append("{}: 'Last' value '{}' is not a number - skipped".format(node_name, last_str))

            if before_val != "-- keep value --":
                self.set_knob(node, 'before', before_val, errors, node_name)
            if after_val != "-- keep value --":
                self.set_knob(node, 'after', after_val, errors, node_name)

            # 4. Frame row: 'frame' is a STRING knob; its interpretation
            #    (expression / start at / offset) is controlled by the
            #    'frame_mode' enum knob - mirrors Nuke's own UI.
            if frame_mode != "-- keep value --":
                self.set_knob(node, 'frame_mode', frame_mode, errors, node_name)
                if frame_val_str:
                    self.set_knob(node, 'frame', frame_val_str, errors, node_name)

            # 5. Missing Frames
            if missing_val != "-- keep value --":
                self.set_knob(node, 'on_error', missing_val, errors, node_name)

            # 6. Raw Data, Premult, Auto Alpha
            if self.chk_raw.checkState() != QtCore.Qt.PartiallyChecked:
                self.set_knob(node, 'raw', bool(self.chk_raw.isChecked()), errors, node_name)

            if self.chk_premult.checkState() != QtCore.Qt.PartiallyChecked:
                self.set_knob(node, 'premultiplied', bool(self.chk_premult.isChecked()), errors, node_name)

            if self.chk_auto_alpha.checkState() != QtCore.Qt.PartiallyChecked:
                self.set_knob(node, 'auto_alpha', bool(self.chk_auto_alpha.isChecked()), errors, node_name)

            # 7. Input Transform / Colorspace (resolved per node against the
            #    node's own live option list - see _set_colorspace)
            if chosen_label != "-- keep value --":
                raw_knob = node.knob('raw')
                if raw_knob is not None:
                    try:
                        if raw_knob.value():
                            raw_knob.setValue(False)
                    except Exception:
                        pass
                self._set_colorspace(node, chosen_label, errors, node_name)

            if len(errors) == node_errors_before:
                ok_nodes += 1
            # a node with a missing optional knob (e.g. no proxy_format) still counts as applied
            elif all('skipped' in e for e in errors[node_errors_before:]):
                ok_nodes += 1

        print("[Batch Read Nodes] Applied to {} of {} Read node(s).".format(ok_nodes, len(self.selected_reads)))
        if errors:
            print("[Batch Read Nodes] {} problem(s):".format(len(errors)))
            for e in errors:
                print("  - " + e)

        if errors:
            QtWidgets.QMessageBox.warning(
                self, "Batch Change Read Nodes",
                "{} of {} node(s) had problems:\n\n{}".format(
                    len(self.selected_reads) - ok_nodes, len(self.selected_reads),
                    "\n".join(errors[:20]) + ("\n... and {} more".format(len(errors) - 20) if len(errors) > 20 else "")))
        else:
            QtWidgets.QMessageBox.information(
                self, "Batch Change Read Nodes",
                "Updated {} Read node(s) successfully.".format(ok_nodes))


def batch_change_read_nodes():
    selected_nodes = nuke.selectedNodes()
    selected_reads = [node for node in selected_nodes if node.Class() == 'Read']

    if not selected_reads:
        nuke.message("Please select at least one Read node in the Node Graph.")
        return

    dialog = BatchReadNodesDialog(selected_reads)
    # PySide6 uses exec(); PySide2 uses exec_()
    try:
        accepted = dialog.exec()
    except AttributeError:
        accepted = dialog.exec_()
    if accepted:
        dialog.apply_changes()
