"""Proofreading-markup conventions for handwriting OCR.

A paper is not plain text: students cross words out, insert carets, strike through
and swap characters. Losing those marks loses the answer itself — a crossed-out
instruction reads as an active one, and a caret insertion looks like nothing happened.

This module defines one inline notation and a helper to test whether a transcript
uses it. It is shared by the OCR prompt and by the correction protocol so both
describe marks the same way.
"""
import re

# Order matters only for documentation; parse order is handled by the caller.
MARKS = {
    'del': '删去／划掉',
    'ins': '插入',
    'swap': '替换',
    'move': '调换位置',
}

NOTATION = '''转写时必须保留学生的修改痕迹，用下列方括号标记，不要只写最终文字：
- [删:内容]  学生划掉、涂掉或圈掉的内容，照原样写在冒号后。例：将“报道”删掉[删:，将“报道”删掉]
- [插:内容]  学生用插入符（^、∨）或上方补写新增的字。例：根据2024年相关[插:报道]显示
- [改:A→B]  学生把 A 直接改成 B（涂改、覆盖写）。例：[改:显示→报道]
- [调:A↔B]  学生用调换符号调换顺序。
- [不清]     确实无法辨认的字，不能猜。
被划掉的文字必须在 [删:...] 里保留原样，这样才知道学生原先写了什么、后来否掉了什么。
绝不能因为某个字被划掉就把它从转写中删掉。'''

# Distinguishing a student's crossing-out from the answer sheet's own printed lines is
# the single hardest part of reading a marked-up paper: both are straight lines over
# the same area. Without this guidance the marks are silently read as ordinary text.
MARK_RECOGNITION = '''识别“划掉”时务必区分答题卡印制线与学生笔迹：
作答区本身印有横线（还有可能的竖线、网格）。这些印刷线与试卷上的字形一起出现、颜色和粗细一致、整行贯通，不是学生划的，绝不能被当作删除。
学生划掉的特征是叠加在字上的一道独立线迹：通常只覆盖被否定的那几个字、不贯通整行，笔迹粗细、颜色或走向与印刷线不同，常伴有涂黑、圈住、划叉。横划一般压在字的中部或字上，而不是像印刷线那样托在字底。
判断时逐字看：被那一道线明确压住的字才算划掉；只是落在同一行、但线没有压到字上的，不算。
还有一种更难认的划掉：学生用一两道平行的斜笔直接盖在字上，线的颜色、粗细与字迹完全相同，并且完全局限在被删的那一两个字以内，看起来就像字形本身的一部分，字迹潦草时尤其像。这种不要去找"一条横跨的独立线"，而要这样做：先认出这一两个字正常该写成什么形状，再看它们上面是否多出方向一致、本不属于该字的斜笔；上下贯字的斜笔、两道平行斜笔、交叉的划痕都属于删除。多出来的那两笔破坏了正常字形，就是学生要删掉它。不能因为"看不出是一条完整独立的线""线条和字连在一起"就当作正常笔迹。
本题里最常被学生划掉的词是“根据”和“显示”（划掉任一个都能消除句式杂糅），其次是“左右”。读到这几个词时务必逐一确认它们上面有没有多出斜笔；确认有，就按删除处理，并在转写里写成 [删:该词]。宁可对有疑问的字再看一遍，也不要默认它没被划掉。
学生划掉的常见情形包括：否掉自己刚写的一段指令、删去原句中的一个词（如把“根据”划掉以消除杂糅）。这类删词正是得分点，若漏认会直接判错。'''


_MARK_RE = None


def has_marks(text):
    """True when the transcript carries at least one proofreading mark."""
    global _MARK_RE
    if _MARK_RE is None:
        import re
        _MARK_RE = re.compile(r'\[(删|插|改|调|不清)\s*[:：]')
    return bool(_MARK_RE.search(str(text or '')))


def strip_marks(text):
    """Remove markup so plain-text comparisons see only the words.

    Deleted runs disappear entirely (they are not part of the answer); inserted and
    changed runs keep the new wording; unclear runs are kept as their literal text.
    Nested marks (a marked run inside another) are handled by depth counting, since
    a regular expression cannot match balanced brackets.
    """
    value = _resolve_nested(str(text or ''))
    value = re.sub(r'\[插\s*[:：]([^\]]*)\]', r'\1', value)
    value = re.sub(r'\[改\s*[:：]([^\]]*?)→([^\]]*)\]', r'\2', value)
    value = re.sub(r'\[调\s*[:：]([^\]]*?)↔([^\]]*)\]', r'\2\1', value)
    return value


_MARK_START = ('删', '插', '改', '调')


def _resolve_nested(value):
    """Drop [删:...] runs (including their nested content) and flatten the rest."""
    out = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == '[':
            match = re.match(r'\[\s*(' + '|'.join(_MARK_START) + r')\s*[:：]', value[index:])
            if match:
                depth = 0
                end = index
                while end < len(value):
                    if value[end] == '[':
                        depth += 1
                    elif value[end] == ']':
                        depth -= 1
                        if depth == 0:
                            break
                    end += 1
                inner = value[index + match.end():end]
                if match.group(1) == '删':
                    pass                       # abandoned: drop it and everything inside
                else:
                    out.append('[' + match.group(1) + ':')
                    out.append(_resolve_nested(inner))
                    out.append(']')
                index = end + 1
                continue
        out.append(char)
        index += 1
    return ''.join(out)
