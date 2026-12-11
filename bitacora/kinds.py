"""File kinds by extension, for attachments and files inside attached archives."""

import os

CATEGORY_EXT = {
    "image": "jpg jpeg png gif bmp tif tiff heic heif webp jfif",
    "raw": "cr2 cr3 crw nef nrw arw dng orf rw2 raf pef srw",
    "video": "mp4 m4v mov avi mkv wmv mpg mpeg 3gp flv webm",
    "audio": "mp3 wav flac aac m4a ogg opus wma aif aiff amr",
    "pdf": "pdf",
    "document": "doc docx docm odt rtf txt md pages tex epub",
    "spreadsheet": "xls xlsx xlsm ods csv tsv numbers",
    "presentation": "ppt pptx pps ppsx odp key",
    "compressed": "zip rar 7z tar gz tgz bz2 xz",
    "email": "eml emlx msg mbox",
    "calendar": "ics vcs",
    "contact": "vcf",
    "executable": "exe msi dll bat cmd com scr jar apk dmg pkg",
}
_EXT = {e: cat for cat, exts in CATEGORY_EXT.items() for e in exts.split()}


def classify(name):
    """(extension, category, None) for a file name; the third value keeps the archivero signature."""
    ext = os.path.splitext((name or "").lower())[1].lstrip(".")
    return ext, _EXT.get(ext, "other"), None
