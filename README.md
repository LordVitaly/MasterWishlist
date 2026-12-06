# Master Wishlist

Offline desktop app for managing a video game collection and wishlist. The interface is currently in Russian.

- Manage owned copies and wanted releases, including platforms, regions, editions and notes.
- Import PriceCharting collection CSVs, wishlist CSVs, and curated XLSX catalogs.
- Review suggested matches rather than auto-confirming fuzzy results.
- Manage series, alternate releases and collections of titles through a portable dictionary.
- Back up SQLite data and export CSV/JSON; export and review structured catalog corrections.

## Run from source

Install Python 3.12 or newer, create a virtual environment, then run these commands from the repository root:

```sh
python -m pip install -r app/requirements.txt
python app/main.py
```

The app creates a local `data/` directory and starts with an empty collection on a fresh setup. This repository deliberately includes **no collection database, catalog workbook, user data or backups**. The only CSV here is an empty [wishlist header template](app/examples/master_wishlist_template.csv).

See the [Russian quick start and import notes](app/README_RU.md).

## Test

```sh
cd app
python -m unittest discover -s tests -t .
python main.py --self-check
```

Use `QT_QPA_PLATFORM=offscreen` for the unit tests on a headless Linux machine. The self-check sets that option automatically and uses a temporary empty database.

## License

Application source is distributed under the [MIT License](LICENSE). Dependencies have [their own licenses](THIRD_PARTY.md).
