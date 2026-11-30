from purple_matrix.matrix_backend.events import Member, RoomState
from purple_matrix.matrix_backend.rooms import assign_im_rooms, diff_members, parse_direct


def state(room_id, peer=None, name="room"):
    return RoomState(room_id, name, "", None, peer is not None, peer, (), 2, "Me", False)


def test_parse_direct_inverts_the_user_to_rooms_map():
    assert parse_direct({"@a:hs": ["!1:hs", "!2:hs"], "@b:hs": ["!2:hs"], "@c:hs": "garbage"}) == {
        "!1:hs": {"@a:hs"}, "!2:hs": {"@a:hs", "@b:hs"},
    }


def test_each_person_gets_one_im_room_the_most_recently_active():
    states = [state("!old", "@a:hs"), state("!new", "@a:hs"), state("!b", "@b:hs"), state("!group")]
    assert assign_im_rooms(states, {"!old": 100, "!new": 200}) == {"!new", "!b"}
    assert assign_im_rooms(states, {"!old": 300, "!new": 200}) == {"!old", "!b"}


def test_without_activity_the_choice_is_stable():
    states = [state("!b", "@a:hs"), state("!a", "@a:hs")]
    assert assign_im_rooms(states, {}) == assign_im_rooms(list(reversed(states)), {}) == {"!b"}


def test_member_diff_reports_joins_leaves_and_renames():
    old = [Member("@a:hs", "Alice", 0), Member("@b:hs", "Bob", 0), Member("@c:hs", "Carol", 50)]
    new = [Member("@a:hs", "Alice", 0), Member("@b:hs", "Robert", 0), Member("@d:hs", "Dave", 0)]
    added, removed, renamed = diff_members(old, new)
    assert [m.user_id for m in added] == ["@d:hs"]
    assert [m.user_id for m in removed] == ["@c:hs"]
    assert [(a.label, b.label) for a, b in renamed] == [("Bob", "Robert")]


def nio_room(users, named=None):
    import nio

    room = nio.MatrixRoom("!r:hs", "@me:hs")
    room.name = named
    for user_id, display in users:
        room.add_member(user_id, display, None)
    return room


def test_a_direct_room_is_named_after_the_person_even_when_nio_says_empty_room():
    from purple_matrix.matrix_backend.rooms import snapshot

    # The other person left (or their member event is not loaded): nio calls such a room "Empty Room".
    room = nio_room([("@me:hs", "Me")])
    assert room.display_name == "Empty Room"
    assert snapshot(room, "@me:hs", {"!r:hs": {"@alice:hs"}}).name == "@alice:hs"

    room = nio_room([("@me:hs", "Me"), ("@alice:hs", "Alice")])
    assert snapshot(room, "@me:hs", {"!r:hs": {"@alice:hs"}}).name == "Alice"


def test_a_named_room_and_a_group_keep_their_names():
    from purple_matrix.matrix_backend.rooms import snapshot

    assert snapshot(nio_room([("@me:hs", "Me"), ("@a:hs", "A")], named="Chat with A"), "@me:hs",
                    {"!r:hs": {"@a:hs"}}).name == "Chat with A"
    assert snapshot(nio_room([("@me:hs", "Me")]), "@me:hs", {}).name == "Empty Room"
