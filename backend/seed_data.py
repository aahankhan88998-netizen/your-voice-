def _lrc(lines, start=4.0, gap=6.0):
    out = []
    for i, line in enumerate(lines):
        t = start + i * gap
        out.append(f"[{int(t // 60):02d}:{t % 60:05.2f}]{line}")
    return "\n".join(out)


SAMPLE_SONGS = [
    {
        "song_id": "sample_chandni_raat",
        "title": "Chandni Raat",
        "artist": "Sample Track",
        "audio_url": "https://www.soundhelix.com/examples/mp3/SoundHelix-Song-1.mp3",
        "cover": "https://images.unsplash.com/photo-1507676184212-d03ab07a01bf?w=400&q=70",
        "lyrics": _lrc([
            "Chandni raat hai, taaron ka saath hai",
            "Dil mein tere liye, ek nayi baat hai",
            "Hawaon mein ghuli, teri khushboo hai",
            "Har pal mere saath, bas tu hi tu hai",
            "Aaja mere yaara, sun le ye dhun",
            "Gaata hai dil mera, sirf tera hi gun",
            "Raaton ki roshni, teri muskaan hai",
            "Tere bina sajna, sab sunsaan hai",
            "Chandni raat hai, taaron ka saath hai",
            "Dil mein tere liye, ek nayi baat hai",
            "La la la, lalala la",
            "Ho ho ho, sun le zara",
        ]),
    },
    {
        "song_id": "sample_dil_ki_dhadkan",
        "title": "Dil Ki Dhadkan",
        "artist": "Sample Track",
        "audio_url": "https://www.soundhelix.com/examples/mp3/SoundHelix-Song-2.mp3",
        "cover": "https://images.unsplash.com/photo-1629327896333-7ecec1515ae5?w=400&q=70",
        "lyrics": _lrc([
            "Dil ki dhadkan bole, tera hi naam",
            "Subah se shaam tak, tu hi mera kaam",
            "Mic utha le yaara, gaana gaayenge",
            "Saare dost milke, mehfil sajayenge",
            "Taal pe naache dil, sur mein hai jaan",
            "Aaj ki raat hai, apni pehchaan",
            "Dil ki dhadkan bole, tera hi naam",
            "Subah se shaam tak, tu hi mera kaam",
            "Oh oh oh, gaate raho",
            "Yeh pal hai apna, muskaate raho",
        ], start=5.0, gap=7.0),
    },
    {
        "song_id": "sample_safar",
        "title": "Safar Suhana",
        "artist": "Sample Track",
        "audio_url": "https://www.soundhelix.com/examples/mp3/SoundHelix-Song-3.mp3",
        "cover": "https://images.unsplash.com/photo-1526218626217-dc65a29bb444?w=400&q=70",
        "lyrics": _lrc([
            "Safar suhana hai, rasta lamba hai",
            "Saath tu chale toh, sab kuch apna hai",
            "Baadal ke us paar, sapno ka shehar",
            "Chal mere humsafar, chal us dagar",
            "Geet naye gaayein, khushiyan lutaayein",
            "Har ek pal ko, yaadgaar banayein",
            "Safar suhana hai, rasta lamba hai",
            "Saath tu chale toh, sab kuch apna hai",
        ], start=3.0, gap=6.5),
    },
]

SAMPLE_ROOMS = [
    {"name": "Madhur Sangeet", "mode": "singing", "announcement": "A gathering of music and melody. Take a seat and sing!",
     "cover": "https://images.unsplash.com/photo-1507676184212-d03ab07a01bf?w=600&q=70"},
    {"name": "Dil Ki Baatein", "mode": "chat", "announcement": "Just chats, friendship and fun. Respect everyone.",
     "cover": "https://images.unsplash.com/photo-1526218626217-dc65a29bb444?w=600&q=70"},
    {"name": "Black Heart KTV", "mode": "ktv", "announcement": "Users on seats can pick two songs simultaneously.",
     "cover": "https://images.unsplash.com/photo-1629327896333-7ecec1515ae5?w=600&q=70"},
]

GIFTS = []

_PREMIUM = [
    ("bouquet", "Rose Girl", 520),
    ("heart-with-ribbon", "Love Bear", 777),
    ("teddy-bear", "Violin Girl", 999),
    ("love-letter", "Cupid Letter", 1314),
    ("butterfly", "Flower Fairy", 1520),
    ("panda", "Bamboo Panda", 1888),
    ("party-popper", "Party Bunny", 2025),
    ("glowing-star", "Star Princess", 2520),
    ("crystal-ball", "Crystal Witch", 2999),
    ("rainbow", "Rainbow Girl", 3400),
    ("full-moon-face", "Moon Bunny", 3888),
    ("sun-with-face", "Sunflower Girl", 4321),
    ("shooting-star", "Star Angel", 4999),
    ("trophy", "Trophy King", 5200),
    ("motorcycle", "Biker Boy", 5555),
    ("racing-car", "Racer Girl", 6066),
    ("speedboat", "Sailor Girl", 6666),
    ("helicopter", "Pilot Boy", 7020),
    ("unicorn", "Unicorn Princess", 7690),
    ("lion", "Lion King", 7999),
    ("airplane", "Jet Girl", 8520),
    ("ship", "Ship Captain", 8888),
    ("ringed-planet", "Space Girl", 9299),
    ("dragon", "Dragon Knight", 9520),
    ("rocket", "Rocket Hero", 10000),
]
GIFTS += [{"id": f"p_{s}", "name": n, "price": p, "image": f"/gifts3d/v2/{s}.webp", "color": "#FFD700", "anim": "figure"} for s, n, p in _PREMIUM]

_VIDEO_GIFTS = [
    (1, "Crystal Castle", 100000),
    (2, "Royal Dance", 200000),
    (3, "Golden Violin", 300000),
    (4, "Aurora Piano", 400000),
    (5, "Cello Angel", 500000),
]
GIFTS += [{"id": f"vg_{i}", "name": n, "price": p, "image": f"/gifts3d/video/vg{i}.jpg", "video": f"/gifts3d/video/vg{i}.mp4",
           "color": "#FFD700", "fx": "video"} for i, n, p in _VIDEO_GIFTS]

GIFTS += [
    {"id": "cp_1", "name": "Moonlight Wheel", "price": 520000, "image": "/gifts3d/cp/cp1.jpg", "video": "/gifts3d/cp/cp1.mp4", "color": "#FF6FB5", "fx": "video", "cp": True},
    {"id": "cp_2", "name": "Rain Dancer", "price": 1314000, "image": "/gifts3d/cp/cp2.jpg", "video": "/gifts3d/cp/cp2.mp4", "color": "#FF6FB5", "fx": "video", "cp": True},
]
