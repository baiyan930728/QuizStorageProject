"""Per-upload PDF names; unrelated to exam batch names or source question content."""
import re
from pathlib import Path


def options(upload, changes=None):
    upload = dict(upload)
    changes = changes or {}
    stem = Path(upload['filename']).stem
    default_name = stem + ('' if stem.endswith('解析') else '解析') + '.pdf'
    default_title = stem if stem.endswith('答案与解析') else stem + '答案与解析'
    values = {}
    for key, column, default, maximum in (
            ('pdfFilename', 'pdf_filename', default_name, 180),
            ('pdfTitle', 'pdf_title', default_title, 200)):
        value = changes.get(key, upload.get(column, ''))
        if not isinstance(value, str):
            raise ValueError('PDF 文件名和首行标题须为文本')
        value = value.strip() or default
        if re.search(r'[\x00-\x1f\x7f]', value):
            raise ValueError('PDF 文件名和首行标题不能包含换行或控制字符')
        if key == 'pdfFilename':
            if re.search(r'[\\/:*?"<>|]', value) or value in ('.', '..'):
                raise ValueError('PDF 文件名不能包含路径或 \\ / : * ? " < > |')
            if not value.lower().endswith('.pdf'):
                value += '.pdf'
        if len(value) > maximum:
            raise ValueError(f'PDF {"文件名" if key == "pdfFilename" else "首行标题"}最多 {maximum} 个字符')
        values[key] = value
    return values


def save(db, upload_id, values):
    db.execute('UPDATE uploads SET pdf_filename=?,pdf_title=? WHERE id=?',
               (values['pdfFilename'], values['pdfTitle'], upload_id))
