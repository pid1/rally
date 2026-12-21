"""The recipe book's pages, and the meal modal's link to it, as the server draws them."""

import re

import pytest

from rally.models import Recipe


def _recipe(**fields) -> Recipe:
    return Recipe(
        **{
            "slug": "bean-chili",
            "name": "Bean Chili",
            "course": "Mains",
            "description": "Better the _next_ day.",
            "yield_text": "Serves 6",
            "ingredients": [
                {"heading": "For the pot", "items": ["2 cans beans", "1 bag corn, thawed"]},
                {"heading": None, "items": ["+ salt to taste"]},
            ],
            "steps": ["Chop _finely_.", "Simmer for 2 hours. Stir."],
            "notes": "A heavy pot helps.",
            "tags": ["winter", "freezes well"],
            "position": 1,
            **fields,
        }
    )


@pytest.fixture
def chili(db_session):
    recipe = _recipe()
    db_session.add(recipe)
    db_session.commit()
    return recipe


def test_an_empty_book_says_how_to_start(client):
    html = client.get("/recipes").text
    assert "The recipe book is empty." in html
    assert 'href="/recipes/new"' in html
    # Nothing to search or filter, so no controls that would do nothing.
    assert 'class="toolbar"' not in html
    assert "/static/archive_list.js" not in html


def test_the_list_page_searches_and_filters_on_the_server(client, chili):
    html = client.get("/recipes").text
    assert 'class="container-empty-state"' not in html
    assert 'id="search-input"' in html and 'id="course-filters"' in html
    assert "endpoint: '/api/recipes'" in html
    assert 'id="btn-load-more"' in html


def test_recipes_can_be_added_and_edited_from_where_they_are_read(client, chili):
    assert 'href="/recipes/new">Add Recipe</a>' in client.get("/recipes").text
    assert 'href="/recipes/bean-chili/edit">Edit</a>' in client.get("/recipes/bean-chili").text
    assert 'id="btn-delete">Delete</button>' in client.get("/recipes/bean-chili/edit").text


def test_a_recipe_page_holds_the_whole_recipe(client, chili):
    html = client.get("/recipes/bean-chili").text
    assert "<title>Rally — Bean Chili</title>" in html
    for text in (
        "Better the <em>next</em> day.",
        "Mains · Serves 6",
        "Tags: winter, freezes well",
        ">For the pot</h4>",
        ">2 cans beans</li>",
        "Chop <em>finely</em>.",
        "<p>A heavy pot helps.</p>",
        'href="/recipes">Back to recipes</a>',
    ):
        assert text in html, text
    # A line that starts with "+" is an ingredient, not a markdown list.
    assert ">+ salt to taste</li>" in html
    assert html.index("2 cans beans") < html.index("salt to taste") < html.index("Chop")


def test_start_ahead_is_in_the_recipes_own_words(client, chili):
    html = client.get("/recipes/bean-chili").text
    ahead = html[html.index("Start ahead") : html.index("Ingredients</h3>")]
    assert re.search(r"Ingredient</span>\s*<span[^>]*>1 bag corn, thawed</span>", ahead)
    assert re.search(r"Step 2</span>\s*<span[^>]*>Simmer for 2 hours\.</span>", ahead)
    assert "Stir." not in ahead


def test_a_recipe_with_nothing_optional_draws_no_empty_sections(client, db_session):
    db_session.add(
        _recipe(
            slug="toast",
            name="Toast",
            course=None,
            description=None,
            yield_text=None,
            ingredients=[{"heading": None, "items": ["Bread"]}],
            steps=["Toast it."],
            notes=None,
            tags=[],
        )
    )
    db_session.commit()
    html = client.get("/recipes/toast").text
    for absent in ("Start ahead", "Tags:", "notes-heading", "recipe-intro", "<h4"):
        assert absent not in html, absent


def test_recipe_text_is_never_markup(client, db_session):
    bad = "<img src=x onerror=alert(1)>"
    db_session.add(
        _recipe(
            name=bad,
            course=bad,
            description=bad,
            yield_text=bad,
            ingredients=[{"heading": bad, "items": [f"{bad}, thawed"]}],
            steps=[f"{bad} for 2 hours."],
            notes=bad,
            tags=[bad],
        )
    )
    db_session.commit()
    html = client.get("/recipes/bean-chili").text
    assert "<img" not in html
    assert html.count("&lt;img src=x") >= 10


def test_a_steps_subheading_is_its_own_line(client, db_session):
    db_session.add(_recipe(steps=["### Sauce\nMelt the butter.", "**To serve**\nPour it over."]))
    db_session.commit()
    html = client.get("/recipes/bean-chili").text
    assert re.search(r"<div>Sauce<br ?/?>\s*Melt the butter\.</div>", html)
    assert re.search(r"<strong>To serve</strong><br ?/?>\s*Pour it over\.", html)


def test_an_unknown_recipe_is_a_404(client, chili):
    assert client.get("/recipes/no-such-dish").status_code == 404


def test_a_recipe_page_marks_recipes_in_the_sidebar(client, chili):
    html = client.get("/recipes/bean-chili").text
    assert '<a href="/recipes" aria-current="page">Recipes</a>' in html


@pytest.mark.parametrize("path", ["/meal-planner", "/meal-planner/previous"])
def test_the_meal_modal_offers_a_recipe_only_with_a_book_to_search(client, db_session, path):
    assert 'id="plan-recipe"' not in client.get(path).text
    db_session.add(_recipe())
    db_session.commit()
    html = client.get(path).text
    assert html.index('id="plan-text"') < html.index('id="plan-recipe"') < html.index("plan-notes")
    assert '<div class="form-message" id="plan-recipe-message" role="alert" hidden></div>' in html
    assert html.index("/static/autocomplete.js") < html.rindex("/static/meal_edit_modal.js")
