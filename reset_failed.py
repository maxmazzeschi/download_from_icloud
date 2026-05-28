import sqlite3

conn = sqlite3.connect('C:/DownloadFromICloud/icloud_download_state.db')

cur = conn.execute(
    "UPDATE photos SET status='pending', error_count=0, last_error=NULL, updated_at=datetime('now') WHERE status='failed'"
)
conn.commit()
print(f'Reset {cur.rowcount} failed records back to pending.')

cur2 = conn.execute(
    "UPDATE photos SET status='pending', error_count=0, updated_at=datetime('now') WHERE status='downloading'"
)
conn.commit()
print(f'Reset {cur2.rowcount} stuck downloading records back to pending.')

for row in conn.execute('SELECT status, COUNT(*) FROM photos GROUP BY status ORDER BY 2 DESC'):
    print(f'  {row[0]:<15} {row[1]:>6}')

conn.close()
