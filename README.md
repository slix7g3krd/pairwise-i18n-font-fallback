# pairwise-i18n-font-fallback

## 领域

应用开发

## 主题

多语言布局与双向文本回退

## 说明

六个核心修复点，均在 `full/i18n.py` 中实现（纯标准库，结果确定、可 JSON 序列化）：

| 问题 | 修复 | 入口 |
| --- | --- | --- |
| 按中文宽度预留，英文长句撑破按钮 | 按文案实测字形宽度排版，支持换行/内边距/字体度量注入 | `i18n_layout_measure` |
| 阿拉伯语下数字/标点整段倒序 | 完整 UAX#9（X/W/N0/N/I/L1/L2/L4），数字与标点作为独立段 | `i18n_bidi_split` |
| 切换瞬间显示键名 | 语言包阻塞加载，全部就绪才激活界面 | `i18n_bundle_blocking` |
| 界面语言与设备区域出现两种格式 | 日期/数字统一按界面语言，设备区域仅记录 | `i18n_format_unify` |
| RTL 下返回箭头指向错误 | 方向语义图标按书写方向镜像（`play_arrow` 等不镜像） | `i18n_icon_mirror` |
| 依赖系统默认字体回退 | 按字体链逐字解析并报告实际命中字体 | `i18n_font_chain` |

另有工作流入口：`load / build / render / validate / metrics / audit /
fallback / determinism / replay`。

所有入口接受 `workspace`（映射 / JSON 串 / `key=value` 串）及关键字覆盖；
字段缺失时使用内置演示场景，便于冒烟测试。

## 目录

- `full/__init__.py`
- `full/i18n.py`：15 个公开入口 + UAX#9 / 布局 / 格式化实现
- `tests/test_i18n.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

当前状态：15 个用例全部通过。
