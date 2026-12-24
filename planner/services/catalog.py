"""What the trip filters mean: categories, labels, visit lengths."""

INTERESTS = {
    "photos": ("Photo spots", ["photo_spot"]),
    "nature": ("Parks and nature", ["national_park", "park", "canyon", "natural_wonder", "mountain", "garden"]),
    "water": ("Lakes, falls and beaches", ["lake", "waterfall", "beach"]),
    "landmarks": ("Landmarks and roadside", ["landmark", "lighthouse", "roadside"]),
    "history": ("History", ["history", "ghost_town", "open_air_museum", "railway"]),
    "museums": ("Museums", ["museum"]),
    "family": ("Family fun", ["theme_park", "zoo", "aquarium"]),
    "food": ("Wineries, breweries and markets", ["winery", "brewery", "distillery", "market"]),
}

STAYS = {
    "hotel": "Hotels",
    "motel": "Motels",
    "inn": "Inns and B&Bs",
    "campground": "Campgrounds",
    "cabin": "Cabins",
    "hostel": "Hostels",
}

# category: (label, minutes people usually spend there)
CATEGORIES = {
    "national_park": ("National park", 120), "park": ("Park", 60), "canyon": ("Canyon", 60),
    "natural_wonder": ("Natural wonder", 45), "mountain": ("Mountain view", 15), "garden": ("Garden", 60),
    "lake": ("Lake", 45), "waterfall": ("Waterfall", 40), "beach": ("Beach", 60), "landmark": ("Landmark", 30),
    "lighthouse": ("Lighthouse", 30), "roadside": ("Roadside stop", 20), "history": ("Historic site", 45),
    "ghost_town": ("Ghost town", 45), "open_air_museum": ("Heritage village", 90), "railway": ("Heritage railway", 90),
    "museum": ("Museum", 75), "theme_park": ("Theme park", 180), "zoo": ("Zoo", 120), "aquarium": ("Aquarium", 90),
    "winery": ("Winery", 45), "brewery": ("Brewery", 45), "distillery": ("Distillery", 45), "market": ("Market", 30),
    "photo_spot": ("Photo stop", 15),
    "hotel": ("Hotel", 0), "motel": ("Motel", 0), "inn": ("Inn or B&B", 0), "campground": ("Campground", 0),
    "cabin": ("Cabin", 0), "hostel": ("Hostel", 0), "gas": ("Gas station", 10), "charger": ("Fast charger", 35),
}  # fmt: skip

INTEREST_OF = {category: key for key, (_, cats) in INTERESTS.items() for category in cats}


def label(category):
    return CATEGORIES.get(category, (category.replace("_", " ").capitalize(), 0))[0]


def minutes(category):
    return CATEGORIES.get(category, ("", 30))[1]


def sight_categories(interests):
    return [category for key in interests if key in INTERESTS for category in INTERESTS[key][1]]


def icon(place):
    return INTEREST_OF.get(place["category"], "landmarks") if place["kind"] == "sight" else place["kind"]
