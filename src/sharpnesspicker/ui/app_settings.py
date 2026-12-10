"""设置的读写：把「界面控件状态」与「JSON 字段」集中在一处映射。

原实现里这段映射被复制了三份（Ctrl+S、30 秒自动保存、退出保存），且三份
字段不一致——自动保存会悄悄丢掉对齐相关设置。现在只保留一份。
"""

from __future__ import annotations

import json
import os
import threading
import time

from PyQt5.QtWidgets import QApplication

from ..app.pipeline import RawSharpnessPicker
from ..app.service import ProcessingService
from ..core.logging import get_logger
from ..core.paths import batches_dir
from ..infra.imageio import load_thumb
from ..infra.storage import load_batch_index
from .notify import _close_warning, _notify
from .preview_dialog import FullPreviewDialog
from .ranking import RankingPage

log = get_logger(__name__)


def collect_settings(window) -> dict:
    """把当前界面状态映射成可持久化的字段（唯一实现）。"""
    return {
        'theme': {0: 'dark', 1: 'light', 2: 'auto'}.get(
            window._theme_card.comboBox.currentIndex(), 'auto'),
        'mica': window._mica_card.switchButton.isChecked(),
        'crop_size': window._crop_card.slider.value(),
        'jump': window._jump_card.switchButton.isChecked(),
        'workers': window._workers_card.comboBox.currentText(),
        'output_mode': window._output_card.comboBox.currentIndex(),
        'output_path': window._output_path_edit.text(),
        'sound_idx': window._sound_card.comboBox.currentIndex(),
        'cleanup': window._cleanup_card.comboBox.currentIndex(),
        'notify': window._notify_card.switchButton.isChecked(),
        'detect_mode': window._detect_card.comboBox.currentIndex(),
        'force_no_exif': window._no_exif_card.switchButton.isChecked(),
        'denoise_mode': window._denoise_card.comboBox.currentIndex(),
        'denoise_strength': window._denoise_strength_card.slider.value(),
        'iso_auto': window._iso_denoise_card.switchButton.isChecked(),
        'iso_threshold': window._iso_threshold_card.slider.value(),
        'dynamic_threads': window._dynamic_thread_card.switchButton.isChecked(),
        'phash_threshold': window._phash_threshold_card.slider.value(),
        'thumb_full': window._thumb_full_card.comboBox.currentIndex(),
        'recursive': window._recursive_card.switchButton.isChecked(),
        'auto_align': window._align_card.switchButton.isChecked(),
        'auto_align_auto': window._align_auto_card.switchButton.isChecked(),
    }


def apply_settings(app, window, settings: dict) -> None:
    """把持久化字段回填到界面控件，并恢复历史批次。"""
    # 延迟导入：缩略图模式切换需要在主窗口上重建网格
    from .main_window import _reload_thumbs
    # ── 从 JSON 恢复所有设置 ──
    mica = settings.get('mica', True)
    window._mica_card.switchButton.setChecked(mica)

    crop_saved = settings.get('crop_size', 800)
    window._crop_card.slider.setValue(crop_saved)
    window._dash.crop_slider.setValue(crop_saved)
    window._dash._crop_size = crop_saved
    window._dash.crop_lbl.setText(f"{crop_saved}×{crop_saved}")

    jump_saved = settings.get('jump', False)
    window._jump_card.switchButton.setChecked(jump_saved)

    workers_saved = settings.get('workers', '8')
    idx_w = max(0, window._workers_card.comboBox.findText(workers_saved))
    window._workers_card.comboBox.setCurrentIndex(idx_w)

    output_mode = settings.get('output_mode', 0)
    window._output_card.comboBox.setCurrentIndex(output_mode)
    RankingPage._delete_output_mode = output_mode
    FullPreviewDialog._output_mode = output_mode
    window._output_path_widget.setVisible(output_mode == 2)

    output_path = settings.get('output_path', '未选择')
    window._output_path_edit.setText(output_path)

    sound_idx = settings.get('sound_idx', 0)
    window._sound_card.comboBox.setCurrentIndex(min(sound_idx, window._sound_card.comboBox.count() - 1))

    cleanup_idx = settings.get('cleanup', 2)
    window._cleanup_card.comboBox.setCurrentIndex(cleanup_idx)

    notify_saved = settings.get('notify', False)
    window._notify_card.switchButton.setChecked(notify_saved)
    app.setProperty('notify_enabled', notify_saved)

    # ── 分组设置（在批次恢复之后才触发完整原图缩略图加载） ──
    detect_mode = settings.get('detect_mode', 0)
    window._detect_card.comboBox.setCurrentIndex(detect_mode)
    window._dash._detect_combo.setCurrentIndex(detect_mode)
    force_no_exif = settings.get('force_no_exif', False)
    window._no_exif_card.switchButton.setChecked(force_no_exif)
    window._align_card.switchButton.setChecked(settings.get('auto_align', True))
    window._align_auto_card.switchButton.setChecked(settings.get('auto_align_auto', True))
    denoise_mode = settings.get('denoise_mode', 1)
    window._denoise_card.comboBox.setCurrentIndex(denoise_mode)
    denoise_strength = settings.get('denoise_strength', 30)
    window._denoise_strength_card.slider.setValue(denoise_strength)
    window._denoise_strength_card.contentLabel.setText(str(denoise_strength))
    window._iso_denoise_card.switchButton.setChecked(settings.get('iso_auto', False))
    window._iso_threshold_card.slider.setValue(settings.get('iso_threshold', 2000))
    dynamic_on = settings.get('dynamic_threads', True)
    window._dynamic_thread_card.switchButton.setChecked(dynamic_on)
    ProcessingService.instance().configure(dynamic=dynamic_on)
    from PyQt5.QtCore import QTimer as _PermitTimer
    _permit_timer = _PermitTimer()
    _permit_timer.timeout.connect(lambda: window._dynamic_thread_card.setTitle(
        f"内存自适应 · 当前: {RawSharpnessPicker._current_permits} 线程"))
    _permit_timer.start(1000)
    phash_threshold = settings.get('phash_threshold', 20)
    window._phash_threshold_card.slider.setValue(phash_threshold)

    # ── 恢复保存的批次（显示加载提示） ──
    nav_widget = window.navigationInterface
    if cleanup_idx != 0:  # 非「关闭即清空」模式才恢复
        saved = load_batch_index()
        n_batches = len(saved)
        window._dash.scanning_lbl.setText(f"正在加载 {n_batches} 个批次...")
        window._dash.scanning_lbl.setVisible(True)
        if n_batches > 10:
            window._scan_warning = _notify('warning', "提示", "正在加载历史排名，不建议操作界面",
                                                   duration=-1, parent=window)
        QApplication.processEvents()
        now = time.time()
        for i, bd in enumerate(saved):
            if cleanup_idx == 1 and now - bd.get('timestamp', 0) > 86400:
                continue
            info = window._bm.restore_batch(bd)
            window._add_batch_nav(info.id, info.name, defer_add=True)
            if i % 5 == 0:
                window._dash.scanning_lbl.setText(f"正在加载 {i+1}/{n_batches} 个批次")
                QApplication.processEvents()
        window._dash.scanning_lbl.setVisible(False)
        window._flush_deferred_navs()
        # 立即用索引数据刷新网格（缩略图先显示占位/裁切图，不加载完整结果）
        window.all_batches_page.refresh()
        _close_warning(window)
        # 后台线程预热冠军缩略图缓存：只解析各批次文件里的冠军路径与内嵌
        # 缩略图，不实例化完整结果（区域数组），界面保持流畅；每 8 批刷新一次
        if RankingPage._thumb_mode >= 1 and window._bm.order:
            def _warm_thumbs():
                try:
                    _tsize = max(80, window.all_batches_page._card_w - 40)
                    _n = 0
                    for _b in list(window._bm.all_batches()):
                        try:
                            _bf = os.path.join(batches_dir(), f"b_{_b.id}.json")
                            with open(_bf, 'r', encoding='utf-8') as _f:
                                _d = json.load(_f)
                            _r0 = (_d.get('results') or [{}])[0]
                            _p = _r0.get('path', '')
                            if _p and os.path.exists(_p):
                                load_thumb(_p, _tsize, {'full_thumb': _r0.get('full_thumb', '')})
                        except Exception:
                            pass
                        _n += 1
                        if _n % 8 == 0:
                            window._warm_tick.emit()
                    window._warm_tick.emit()
                except Exception:
                    pass
            threading.Thread(target=_warm_thumbs, daemon=True, name="thumb-warm").start()

    # ── 完整原图缩略图模式 ──
    thumb_idx = settings.get('thumb_full', 2)
    RankingPage._thumb_mode = thumb_idx
    window._thumb_full_card.comboBox.setCurrentIndex(thumb_idx)
    window._thumb_full_card.comboBox.currentIndexChanged.connect(
        lambda idx: _reload_thumbs(window, idx))
    recursive_saved = settings.get('recursive', True)
    window._recursive_card.switchButton.setChecked(recursive_saved)
