# pairwise-i18n-font-fallback

## 领域

应用开发

## 主题

多语言布局与双向文本回退

## 说明

布局按文案实测宽度、文本按双向算法分段、图标按方向镜像。

## 目录

- `full/__init__.py`
- `full/i18n.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_i18n.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
