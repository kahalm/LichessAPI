"""
upload_study.py
---------------
Liest eine PGN-Datei mit mehreren Spielen und laedt alle als Gamebook-Kapitel
in eine neue Lichess-Studie hoch.

Jedes Spiel wird auf den ersten [%tqu]-Zug gekuerzt (Trainingsposition).
Spiele ohne [%tqu] starten von ihrer FEN-Startstellung bzw. dem Anfang.

Verwendung:
    python upload_study.py <datei.pgn> [Studienname]

Beispiel:
    python upload_study.py meine_puzzles.pgn "Taktik-Training"

Benoetigt:
    pip install python-chess requests python-dotenv
    .env-Datei mit LICHESS_TOKEN=lip_...
"""

import argparse
import io
import os
import re
import sys
import time

import chess
import chess.pgn
import requests
from dotenv import load_dotenv

load_dotenv()

LICHESS_TOKEN = os.getenv('LICHESS_TOKEN', '')


# ---------------------------------------------------------------------------
# PGN-Hilfsfunktionen
# ---------------------------------------------------------------------------

def parse_all_games(pgn_text: str) -> list[chess.pgn.Game]:
    games = []
    stream = io.StringIO(pgn_text)
    while True:
        try:
            game = chess.pgn.read_game(stream)
        except Exception:
            continue
        if game is None:
            break
        if 'FEN' in game.headers and not game.headers['FEN'].strip():
            continue
        games.append(game)
    return games


def trim_to_training_position(game: chess.pgn.Game) -> chess.pgn.Game:
    """Spiel auf die erste [%tqu]-Stellung kuerzen.
    Kein [%tqu] vorhanden -> Original unveraendert zurueckgeben."""
    node = game
    while True:
        if '[%tqu' in (node.comment or ''):
            break
        if not node.variations:
            return game
        node = node.variations[0]

    if node is game:
        return game  # [%tqu] schon im Root-Kommentar

    tqu_board = node.board()
    new_game = chess.pgn.Game()
    new_game.setup(tqu_board)
    for key, val in game.headers.items():
        if key not in ('FEN', 'SetUp'):
            new_game.headers[key] = val
    new_game.comment = ''

    def _copy(src, dst, board):
        for var in src.variations:
            if var.move not in board.legal_moves:
                continue
            child = dst.add_variation(
                var.move,
                comment=var.comment,
                starting_comment=var.starting_comment,
                nags=list(var.nags),
            )
            nb = board.copy()
            nb.push(var.move)
            _copy(var, child, nb)

    _copy(node, new_game, tqu_board)
    return new_game


def clean_pgn(pgn_text: str) -> str:
    """ChessBase-Annotationen entfernen, die Lichess nicht versteht."""
    pgn_text = re.sub(r'\[%tqu\b[^\]]*\]', '', pgn_text)
    pgn_text = re.sub(r'\{\s*\}', '', pgn_text)
    return pgn_text


def chapter_name(game: chess.pgn.Game, index: int) -> str:
    h = dict(game.headers)
    name = h.get('White', h.get('Event', f'Kapitel {index + 1}'))
    return name[:70]


# ---------------------------------------------------------------------------
# Lichess-API
# ---------------------------------------------------------------------------

def _auth() -> dict:
    if not LICHESS_TOKEN:
        print('FEHLER: LICHESS_TOKEN nicht gesetzt. .env-Datei pruefen.')
        sys.exit(1)
    return {'Authorization': f'Bearer {LICHESS_TOKEN}'}


def create_study(name: str) -> tuple[str, str]:
    """Neue Studie anlegen. Gibt (study_id, default_chapter_id) zurueck."""
    r = requests.post(
        'https://lichess.org/api/study',
        data={
            'name':       name,
            'visibility': 'unlisted',
            'computer':   'everyone',
            'explorer':   'everyone',
            'cloneable':  'everyone',
            'shareable':  'everyone',
            'chat':       'everyone',
        },
        headers=_auth(),
        timeout=20,
    )
    r.raise_for_status()
    study_id = r.json()['id']
    print(f'  Studie angelegt: {study_id}')

    # Leeres Auto-Kapitel merken
    pgn_resp = requests.get(
        f'https://lichess.org/api/study/{study_id}.pgn',
        headers=_auth(),
        timeout=15,
    )
    default_chapter_id = ''
    if pgn_resp.status_code == 200:
        dg = chess.pgn.read_game(io.StringIO(pgn_resp.text))
        if dg:
            default_chapter_id = dg.headers.get('ChapterURL', '').rstrip('/').split('/')[-1]

    return study_id, default_chapter_id


def import_chapter(study_id: str, pgn_text: str, name: str) -> str:
    """PGN als Gamebook-Kapitel importieren. Gibt chapter_id zurueck."""
    r = requests.post(
        f'https://lichess.org/api/study/{study_id}/import-pgn',
        data={'pgn': pgn_text, 'name': name, 'mode': 'gamebook'},
        headers=_auth(),
        timeout=20,
    )
    r.raise_for_status()
    chapters = r.json().get('chapters', [])
    chapter_id = chapters[-1].get('id', '') if chapters else ''
    return chapter_id


def delete_chapter(study_id: str, chapter_id: str):
    requests.delete(
        f'https://lichess.org/api/study/{study_id}/{chapter_id}',
        headers=_auth(),
        timeout=10,
    )


# ---------------------------------------------------------------------------
# Hauptlogik
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description='PGN als Lichess-Studie hochladen')
    parser.add_argument('pgn', help='Pfad zur PGN-Datei')
    parser.add_argument('name', nargs='?', default='', help='Studienname (optional)')
    args = parser.parse_args()

    if not os.path.isfile(args.pgn):
        print(f'FEHLER: Datei nicht gefunden: {args.pgn}')
        sys.exit(1)

    with open(args.pgn, encoding='utf-8', errors='replace') as f:
        pgn_text = f.read()

    games = parse_all_games(pgn_text)
    if not games:
        print('FEHLER: Keine gueltigen Spiele in der PGN-Datei gefunden.')
        sys.exit(1)

    print(f'{len(games)} Spiel(e) gefunden.')

    study_name = args.name or os.path.splitext(os.path.basename(args.pgn))[0]
    if len(study_name) > 100:
        study_name = study_name[:97] + '...'

    print(f'Lege Studie an: "{study_name}"')
    study_id, default_chapter_id = create_study(study_name)

    first_chapter_id = ''
    ok = 0
    for i, original_game in enumerate(games):
        game = trim_to_training_position(original_game)
        trimmed = game is not original_game
        name = chapter_name(game, i)

        exporter = chess.pgn.StringExporter(headers=True, variations=True, comments=True)
        pgn = clean_pgn(game.accept(exporter))

        try:
            chapter_id = import_chapter(study_id, pgn, name)
            if not first_chapter_id and chapter_id:
                first_chapter_id = chapter_id
            trim_info = ' (gekuerzt)' if trimmed else ''
            print(f'  [{i+1}/{len(games)}] {name}{trim_info}  -> {chapter_id}')
            ok += 1
        except requests.HTTPError as e:
            print(f'  [{i+1}/{len(games)}] FEHLER bei "{name}": {e}')

        if i < len(games) - 1:
            time.sleep(1)  # kurze Pause gegen Rate-Limit

    # Leeres Auto-Kapitel loeschen
    if default_chapter_id:
        delete_chapter(study_id, default_chapter_id)
        print(f'  Auto-Kapitel geloescht: {default_chapter_id}')

    url = f'https://lichess.org/study/{study_id}'
    if first_chapter_id:
        url += f'/{first_chapter_id}'

    print(f'\n{ok}/{len(games)} Kapitel hochgeladen.')
    print(f'Studie: {url}')


if __name__ == '__main__':
    main()
