r"""``latex/segmenter`` 参数读取、保护调用与 argspec 分派 mixin 组合位。

``_Args`` 实现体按域拆为五叶（链式继承）：
``args.read`` 拉取/回放契约 → ``args.protect`` 保护调用/keyval 尾参 →
``args.prose`` 散文参挖掘+子扫渲染 → ``args.chunk`` chunk-arg 族+argspec
分派 → ``args.handlers`` 各行 handler。本文件是组合位薄门面。
"""

from texlate.latex.segmenter.args.handlers import _ArgsHandlers


class _Args(_ArgsHandlers):
    """``_Args`` mixin 组合位——实现体分居五叶（链式继承）。"""
