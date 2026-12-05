import sqlite3
from contextlib import contextmanager
import os
from pathlib import Path


DATABASE_PATH = Path(os.getenv("HOMEHUB_DATABASE_PATH", Path(__file__).with_name("homehub.db")))


@contextmanager
def get_connection():
    connection = sqlite3.connect(DATABASE_PATH)
    connection.row_factory = sqlite3.Row

    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_database():
    with get_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS properties (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                property_type TEXT NOT NULL,
                location TEXT NOT NULL,
                price REAL NOT NULL,
                bedrooms INTEGER NOT NULL,
                bathrooms INTEGER NOT NULL,
                description TEXT NOT NULL,
                offer_type TEXT NOT NULL DEFAULT 'Sell',
                area_value REAL,
                area_unit TEXT NOT NULL DEFAULT 'sq. ft.',
                area_sqft REAL,
                balconies INTEGER NOT NULL DEFAULT 0,
                floor_number INTEGER,
                price_negotiable INTEGER NOT NULL DEFAULT 0,
                furnishing TEXT,
                owner_name TEXT,
                phone TEXT,
                whatsapp_number TEXT,
                email TEXT,
                photos_json TEXT NOT NULL DEFAULT '[]',
                user_id INTEGER REFERENCES users(id),
                demo_key TEXT,
                status TEXT NOT NULL DEFAULT 'Under Review',
                views INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        existing_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(properties)")
        }
        new_columns = {
            "offer_type": "TEXT NOT NULL DEFAULT 'Sell'",
            "area_value": "REAL",
            "area_unit": "TEXT NOT NULL DEFAULT 'sq. ft.'",
            "area_sqft": "REAL",
            "balconies": "INTEGER NOT NULL DEFAULT 0",
            "floor_number": "INTEGER",
            "price_negotiable": "INTEGER NOT NULL DEFAULT 0",
            "furnishing": "TEXT",
            "owner_name": "TEXT",
            "phone": "TEXT",
            "whatsapp_number": "TEXT",
            "email": "TEXT",
            "photos_json": "TEXT NOT NULL DEFAULT '[]'",
            "user_id": "INTEGER REFERENCES users(id)",
            "demo_key": "TEXT",
            "status": "TEXT NOT NULL DEFAULT 'Live'",
            "views": "INTEGER NOT NULL DEFAULT 0",
        }
        for name, definition in new_columns.items():
            if name not in existing_columns:
                connection.execute(f"ALTER TABLE properties ADD COLUMN {name} {definition}")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                account_type TEXT NOT NULL DEFAULT 'buyer',
                phone TEXT,
                whatsapp_number TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                token_version INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        existing_user_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(users)")
        }
        new_user_columns = {
            "roles_json": "TEXT NOT NULL DEFAULT '[]'",
            "active_role": "TEXT",
            "rental_preferences_json": "TEXT NOT NULL DEFAULT '{}'",
        }
        for name, definition in new_user_columns.items():
            if name not in existing_user_columns:
                connection.execute(f"ALTER TABLE users ADD COLUMN {name} {definition}")
        connection.execute(
            """
            UPDATE users
            SET roles_json = '["buyer","seller","renter"]',
            active_role = CASE
                WHEN active_role IN ('buyer', 'seller', 'renter') THEN active_role
                WHEN account_type = 'seller' THEN 'seller'
                WHEN account_type = 'tenant' THEN 'renter'
                ELSE 'buyer'
            END
            WHERE role != 'admin'
              AND (
                  roles_json IS NULL
                  OR roles_json != '["buyer","seller","renter"]'
                  OR active_role IS NULL
                  OR active_role NOT IN ('buyer', 'seller', 'renter')
              )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS inquiries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                property_id INTEGER NOT NULL REFERENCES properties(id),
                message TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'New',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                inquiry_id INTEGER NOT NULL UNIQUE REFERENCES inquiries(id),
                property_id INTEGER NOT NULL REFERENCES properties(id),
                buyer_user_id INTEGER NOT NULL REFERENCES users(id),
                owner_user_id INTEGER NOT NULL REFERENCES users(id),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                sender_user_id INTEGER NOT NULL REFERENCES users(id),
                receiver_user_id INTEGER REFERENCES users(id),
                reply_to_message_id INTEGER REFERENCES messages(id),
                message_type TEXT NOT NULL DEFAULT 'text',
                body TEXT NOT NULL DEFAULT '',
                image_file TEXT,
                image_mime TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                delivered_at TEXT,
                read_at TEXT
            )
            """
        )
        existing_message_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(messages)")
        }
        new_message_columns = {
            "receiver_user_id": "INTEGER REFERENCES users(id)",
            "reply_to_message_id": "INTEGER REFERENCES messages(id)",
            "message_type": "TEXT NOT NULL DEFAULT 'text'",
        }
        for name, definition in new_message_columns.items():
            if name not in existing_message_columns:
                connection.execute(f"ALTER TABLE messages ADD COLUMN {name} {definition}")
        connection.execute(
            """
            UPDATE messages
            SET receiver_user_id = (
                SELECT CASE
                    WHEN messages.sender_user_id = conversations.buyer_user_id
                        THEN conversations.owner_user_id
                    ELSE conversations.buyer_user_id
                END
                FROM conversations
                WHERE conversations.id = messages.conversation_id
            )
            WHERE receiver_user_id IS NULL
            """
        )
        connection.execute(
            """
            INSERT INTO conversations (inquiry_id, property_id, buyer_user_id, owner_user_id, created_at, updated_at)
            SELECT i.id, i.property_id, i.user_id, p.user_id, i.created_at, i.created_at
            FROM inquiries i
            JOIN properties p ON p.id = i.property_id
            WHERE p.user_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM conversations c WHERE c.inquiry_id = i.id)
              AND NOT EXISTS (
                  SELECT 1 FROM conversations c
                  WHERE c.property_id = i.property_id
                    AND c.buyer_user_id = i.user_id
                    AND c.owner_user_id = p.user_id
              )
            """
        )
        connection.execute(
            """
            INSERT INTO messages (
                conversation_id, sender_user_id, receiver_user_id, body, created_at
            )
            SELECT c.id, i.user_id, c.owner_user_id, i.message, i.created_at
            FROM conversations c
            JOIN inquiries i ON i.id = c.inquiry_id
            WHERE trim(i.message) != ''
              AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id)
            """
        )
        duplicate_conversations = connection.execute(
            """
            SELECT property_id, buyer_user_id, owner_user_id,
                   MIN(id) AS canonical_id, MAX(updated_at) AS latest_updated_at
            FROM conversations
            GROUP BY property_id, buyer_user_id, owner_user_id
            HAVING COUNT(*) > 1
            """
        ).fetchall()
        for duplicate_group in duplicate_conversations:
            duplicates = connection.execute(
                """
                SELECT id FROM conversations
                WHERE property_id = ? AND buyer_user_id = ? AND owner_user_id = ?
                  AND id != ?
                ORDER BY id
                """,
                (
                    duplicate_group["property_id"],
                    duplicate_group["buyer_user_id"],
                    duplicate_group["owner_user_id"],
                    duplicate_group["canonical_id"],
                ),
            ).fetchall()
            for duplicate in duplicates:
                connection.execute(
                    "UPDATE messages SET conversation_id = ? WHERE conversation_id = ?",
                    (duplicate_group["canonical_id"], duplicate["id"]),
                )
                connection.execute("DELETE FROM conversations WHERE id = ?", (duplicate["id"],))
            connection.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (duplicate_group["latest_updated_at"], duplicate_group["canonical_id"]),
            )
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_conversations_property_buyer_owner
            ON conversations(property_id, buyer_user_id, owner_user_id)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS user_wishlist (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                property_id INTEGER NOT NULL REFERENCES properties(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, property_id)
            )
            """
        )
        connection.execute("CREATE INDEX IF NOT EXISTS idx_properties_user_id ON properties(user_id)")
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_properties_demo_key
            ON properties(demo_key) WHERE demo_key IS NOT NULL
            """
        )
        connection.execute("CREATE INDEX IF NOT EXISTS idx_properties_status ON properties(status)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_inquiries_user_id ON inquiries(user_id)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_inquiries_property_id ON inquiries(property_id)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_conversations_buyer ON conversations(buyer_user_id, updated_at)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_conversations_owner ON conversations(owner_user_id, updated_at)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, id)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_messages_unread ON messages(conversation_id, sender_user_id, read_at)")
