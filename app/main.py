"""Windows/Desktop entry point. No server, no network, no dependency installation here."""
from __future__ import annotations
import argparse
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
import tempfile
import traceback
from wishlist.storage import (data_directory,prepare_directories,choose_database,
    remember_database,migrate_database)


def base_directory() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parent

def user_directory() -> Path:
    if os.name=='nt':return Path(os.environ.get('LOCALAPPDATA',Path.home()/'AppData'/'Local'))/'MasterWishlist'
    return Path(os.environ.get('XDG_DATA_HOME',Path.home()/'.local'/'share'))/'MasterWishlist'

def emergency_message(message: str):
    if os.name=='nt':
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,message,'Master Wishlist — ошибка запуска',0x10)
            return
        except Exception:pass
    print(message,file=sys.stderr)

def run(argv=None) -> int:
    parser=argparse.ArgumentParser(description='Offline Master Wishlist')
    parser.add_argument('--data-dir',type=Path)
    parser.add_argument('--database',type=Path)
    parser.add_argument('--self-check',action='store_true',help='Run a headless GUI startup check on a temporary database')
    parser.add_argument('--initialize-data',action='store_true',help='Prepare or migrate application data without opening the window')
    args=parser.parse_args(argv)
    root=base_directory();resources=Path(getattr(sys,'_MEIPASS',root))
    home=data_directory(root,frozen=bool(getattr(sys,'frozen',False)))
    temp=None;legacy=None
    if args.self_check:
        os.environ['QT_QPA_PLATFORM']='offscreen';temp=tempfile.TemporaryDirectory(prefix='master_wishlist_check_');db_path=Path(temp.name)/'collection.db'
    else:
        requested=args.database or (args.data_dir/'collection.db' if args.data_dir else None)
        try:db_path,legacy=choose_database(home,user_directory(),root,requested)
        except Exception as exc:
            emergency_message(str(exc));return 2
        prepare_directories(home)
    db_path.parent.mkdir(parents=True,exist_ok=True)
    logs=db_path.parent/'logs';logs.mkdir(exist_ok=True)
    handler=RotatingFileHandler(logs/'application.log',maxBytes=1_000_000,backupCount=3,encoding='utf-8')
    logging.basicConfig(level=logging.INFO,handlers=[handler],format='%(asctime)s %(levelname)s %(message)s')
    try:
        from PySide6.QtCore import QLockFile,QTimer
        from PySide6.QtWidgets import QApplication
        from wishlist.database import Database
        from wishlist.ui import MainWindow
        from wishlist.dialogs import tell
        from wishlist.theme import apply_theme
    except Exception:
        details=traceback.format_exc();logging.error(details)
        logging.shutdown()
        if temp:temp.cleanup()
        emergency_message('Не удалось загрузить компоненты приложения.\nУстановите зависимости из requirements.txt согласно README.\n\nЖурнал: '+str(logs/'application.log')+'\n\n'+details[-1800:]);return 2
    app=QApplication(sys.argv[:1]);app.setApplicationName('Master Wishlist');app.setOrganizationName('PersonalCollection')
    apply_theme(app)
    lock=QLockFile(str(db_path)+'.lock');lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        tell(None,'База уже открыта','Для этой базы уже работает другой экземпляр программы, либо папка недоступна.\n\n'+str(db_path),error=True)
        logging.shutdown()
        if temp:temp.cleanup()
        return 3
    db=None;switch_path=[];legacy_lock=None
    try:
        if legacy:
            legacy_lock=QLockFile(str(legacy)+'.lock');legacy_lock.setStaleLockTime(0)
            if not legacy_lock.tryLock(100):
                raise RuntimeError('Закройте программу, использующую старую базу, и повторите перенос:\n'+str(legacy))
            migrate_database(legacy,db_path)
        prepare_directories(db_path.parent)
        db=Database(db_path)
        from wishlist.handoff import recover_files
        recover_files(db)
        if not args.self_check:remember_database(home,db_path)
        if args.initialize_data and not args.self_check:
            print('DATA_READY: '+str(db.path))
            return 0
        def switch(path):
            if path.resolve()==db.path:return
            # Check schema in the new process, before persisting the new default path.
            switch_path.append(path.resolve());window.close()
        window=MainWindow(db,resources,switch_callback=None if args.self_check else switch,managed_root=home)
        def exception_hook(kind,value,tb):
            detail=''.join(traceback.format_exception(kind,value,tb));logging.error(detail)
            tell(window,'Ошибка операции',str(value)+'\n\nПодробности записаны в '+str(logs/'application.log'),error=True,details=detail)
        sys.excepthook=exception_hook
        if args.self_check:
            window.show();app.processEvents();assert window.model.rowCount()==0
            window.close();app.processEvents();print('GUI_SELF_CHECK: PASS')
            result=0
        else:
            screen=app.primaryScreen().availableGeometry()
            window.resize(min(window.width(),max(900,screen.width()-40)),min(window.height(),max(640,screen.height()-70)))
            window.show();result=app.exec()
    except Exception:
        detail=traceback.format_exc();logging.error(detail);emergency_message('Не удалось открыть программу.\n\n'+detail+'\nЖурнал: '+str(logs/'application.log'));result=2
    finally:
        if db:db.close()
        if legacy_lock:legacy_lock.unlock()
        lock.unlock()
        logging.shutdown()
        if temp:temp.cleanup()
    if switch_path:
        import subprocess
        cmd=[sys.executable]
        if not getattr(sys,'frozen',False):cmd.append(str(root/'main.py'))
        cmd+=['--database',str(switch_path[-1])]
        subprocess.Popen(cmd,cwd=str(root))
    return result

if __name__=='__main__':
    try:raise SystemExit(run())
    except Exception:
        emergency_message(traceback.format_exc());raise
