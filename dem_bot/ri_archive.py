"""Bounded RI workbook bundles; never extract paths to disk."""

import io
import zipfile


def workbook_members(archive):
    names = archive.namelist()
    if {"[Content_Types].xml", "xl/workbook.xml"} <= set(names):
        return None
    members = archive.infolist()
    if (
        not 1 <= len(members) <= 20
        or len(set(names)) != len(names)
        or sum(i.file_size for i in members) > 128 * 1024 * 1024
        or any(
            i.is_dir()
            or i.flag_bits & 1
            or "/" in i.filename
            or "\\" in i.filename
            or not i.filename.lower().endswith(".xlsx")
            or i.file_size > 32 * 1024 * 1024
            for i in members
        )
    ):
        raise ValueError("ZIP RI không hợp lệ hoặc vượt giới hạn dung lượng.")
    return sorted(members, key=lambda i: i.filename)


def validate(content):
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        members = workbook_members(archive)
        if members is not None:
            for member in members:
                with zipfile.ZipFile(io.BytesIO(archive.read(member))) as book:
                    if workbook_members(book) is not None:
                        raise ValueError("ZIP RI chứa file không phải Excel.")
