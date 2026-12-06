"""Application-owned data paths and lossless migration from older locations."""
from __future__ import annotations
import hashlib
import json
import shutil
import sqlite3
from pathlib import Path
from .domain import ValidationError
from .database import SCHEMA_VERSION


def data_directory(application: Path, *, frozen=False) -> Path:
    return (application / 'data' if frozen else application.parent / 'data').resolve()


def prepare_directories(folder: Path) -> None:
    for name in ('backups', 'logs', 'imports/pricecharting', 'imports/wishlist', 'wishlists', 'pricecharting', 'metadata', 'dictionaries', 'imports/metadata', 'imports/dictionaries'):
        (folder / name).mkdir(parents=True, exist_ok=True)


def managed_database(folder: Path, requested: Path) -> tuple[Path, Path | None]:
    """An external database is copied into data/, never used there in place."""
    folder=folder.resolve();requested=requested.resolve()
    if requested.is_relative_to(folder):
        return requested,None
    if not requested.is_file():
        raise ValidationError('Внешняя база не найдена. Новые базы создавайте внутри папки data программы.')
    key=hashlib.sha256(str(requested).encode('utf-8')).hexdigest()[:12]
    destination=folder/'databases'/key/requested.name
    return destination,requested if not destination.exists() else None


def choose_database(folder: Path, legacy_home: Path, application: Path,
                    requested: Path | None = None) -> tuple[Path, Path | None]:
    if requested is not None:
        return managed_database(folder,requested)
    config=folder/'last_database.txt'
    if config.exists():
        saved=Path(config.read_text('utf-8').strip())
        saved=saved if saved.is_absolute() else folder/saved
        if not saved.is_file():
            raise ValidationError('Ранее выбранная база не найдена: '+str(saved)+
                '\nВерните файл в папку data. Новая пустая база вместо него не создаётся.')
        return managed_database(folder,saved)
    destination=folder/'collection.db'
    if destination.exists():
        return destination,None
    if (application/'portable.flag').exists():
        source=application/'data'/'collection.db'
    elif (legacy_home/'last_database.txt').exists():
        source=Path((legacy_home/'last_database.txt').read_text('utf-8').strip())
        if not source.is_file():
            raise ValidationError('Старая выбранная база не найдена: '+str(source)+
                '\nПеренос остановлен, чтобы не заменить коллекцию пустой базой.')
    else:
        source=legacy_home/'data'/'collection.db'
    return destination,source.resolve() if source.is_file() else None


def remember_database(folder: Path, database: Path) -> None:
    relative=database.resolve().relative_to(folder.resolve())
    config=folder/'last_database.txt';temp=config.with_suffix('.tmp')
    temp.write_text(relative.as_posix(),'utf-8');temp.replace(config)


def copy_tree(source: Path, destination: Path) -> None:
    """Preserve existing archive files; refuse conflicting contents."""
    if not source.is_dir():return
    for path in source.rglob('*'):
        if path.is_symlink():
            raise ValidationError('Перенос ссылок в папке данных не поддерживается: '+str(path))
        target=destination/path.relative_to(source)
        if path.is_dir():target.mkdir(parents=True,exist_ok=True)
        elif path.is_file():
            target.parent.mkdir(parents=True,exist_ok=True)
            if target.exists():
                if hashlib.sha256(target.read_bytes()).digest()!=hashlib.sha256(path.read_bytes()).digest():
                    raise ValidationError('Конфликт файлов при переносе: '+str(target))
            else:shutil.copy2(path,target)


def migrate_database(source: Path, destination: Path) -> None:
    """Caller must hold both application database locks. Original stays intact."""
    if destination.exists():
        raise ValidationError('База назначения уже существует; перезапись запрещена.')
    destination.parent.mkdir(parents=True,exist_ok=True)
    temporary=destination.with_suffix('.migrating')
    if temporary.exists():
        raise ValidationError('Найден незавершённый перенос: '+str(temporary))
    try:
        with sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True) as original:
            if original.execute('PRAGMA user_version').fetchone()[0] not in (1,SCHEMA_VERSION):
                raise ValidationError('Версия старой базы не поддерживается; оригинал оставлен без изменений.')
            with sqlite3.connect(temporary) as copied:
                original.backup(copied)
                if copied.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                    raise ValidationError('Не пройдена проверка перенесённой базы.')
                if copied.execute('PRAGMA foreign_key_check').fetchall():
                    raise ValidationError('В старой базе нарушены связи. Перенос остановлен.')
        # Close handles explicitly: sqlite connection context managers only commit.
        original.close();copied.close()
        for name in ('backups','imports','wishlists','pricecharting','metadata','dictionaries'):
            copy_tree(source.parent/name,destination.parent/name)
        copy_tree(source.parent/'import_files',destination.parent/'imports'/'legacy')
        copy_tree(source.parent/'logs',destination.parent/'logs'/'legacy')
        copied=sqlite3.connect(temporary)
        with copied:
            for iid,raw in copied.execute('SELECT id,report_json FROM imports').fetchall():
                report=json.loads(raw)
                for field in ('backup','source_archive'):
                    if not report.get(field):continue
                    old=Path(report[field])
                    if old.is_absolute() and old.is_relative_to(source.parent):
                        relative=old.relative_to(source.parent)
                        if relative.parts[0]=='import_files':
                            relative=Path('imports','legacy',*relative.parts[1:])
                        report[field]=str(destination.parent/relative)
                copied.execute('UPDATE imports SET report_json=? WHERE id=?',(json.dumps(report,ensure_ascii=False),iid))
        copied.close()
        temporary.replace(destination)
    finally:
        if 'original' in locals():original.close()
        if 'copied' in locals():copied.close()
        temporary.unlink(missing_ok=True)
