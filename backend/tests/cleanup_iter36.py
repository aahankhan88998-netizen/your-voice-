# Iter36 cleanup: remove only records created by iter36 tests (emails test_i36*, given room/lucky ids)
import os, sys
from pymongo import MongoClient

db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
room_id, lucky_id = sys.argv[1], sys.argv[2]
ids = [u["user_id"] for u in db.users.find({"email": {"$regex": r"^test_i36"}}, {"_id": 0, "user_id": 1})]
print("users", len(ids))
print("lucky", db.lucky_gifts.delete_one({"gift_id": lucky_id, "name": "TEST_LuckyUI"}).deleted_count)
print("room", db.rooms.delete_one({"room_id": room_id, "name": "TEST_i36_chat"}).deleted_count)
if ids:
    db.follows.delete_many({"$or": [{"follower_id": {"$in": ids}}, {"following_id": {"$in": ids}}]})
    db.room_presence.delete_many({"user_id": {"$in": ids}})
    db.user_sessions.delete_many({"user_id": {"$in": ids}})
    print("deleted users", db.users.delete_many({"user_id": {"$in": ids}}).deleted_count)
print("leftover dev test sessions", db.user_sessions.delete_many({"session_token": {"$regex": "^test_i36"}}).deleted_count)
