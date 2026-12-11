# Software Requirements Specification

## Simple Movie Watchlist (SMW)

**Version:** 1.0
**Date:** 11 December 2026

---

## 1\. Introduction

### 1.1 Purpose

This document describes the requirements of the Simple Movie Watchlist (SMW). SMW is a small web application in which a user saves the names of movies they want to watch and later finds them again by searching.

### 1.2 Scope

The system has two pages:

1. **Add Movie** – the user enters a movie name and saves it.
2. **Find Movies** – the user searches the saved movies by name.

The system consists of a frontend (HTML/CSS/JavaScript), a backend (REST API), and a database.

---

## 2\. Overall Description

### 2.1 Users

There is one type of user: a person who keeps a personal watchlist. No login is required.

### 2.2 Constraints

- The application runs on a local computer.
- The data is stored in a relational database (for example SQLite).

---

## 3\. Functional Requirements

### 3.1 Navigation (both pages)

| ID | Requirement |
| :---- | :---- |
| FR-1 | Both pages shall show a navigation bar with two links: "Add Movie" and "Find Movies". |
| FR-2 | The link of the current page shall be visibly highlighted. |
| FR-3 | Opening the application root URL (`/`) shall show the Add Movie page. |

### 3.2 Page 1: Add Movie

**Goal:** the user types a movie name and saves it.

**Page elements:**

- Page heading: "Add a Movie"
- A text input labelled "Movie title"
- A "Save" button
- A message area for success and error messages
- A list of the 5 most recently added movies (newest first)

| ID | Requirement |
| :---- | :---- |
| FR-4 | The user shall be able to type a movie name into the "Movie title" field. |
| FR-5 | When the user clicks "Save" or presses Enter, the system shall save the movie name. |
| FR-6 | Leading and trailing spaces shall be removed from the movie name before saving. |
| FR-7 | An empty movie name (or one with only spaces) shall not be saved. The message "Please enter a movie title." shall be shown. |
| FR-8 | A movie name longer than 150 characters shall not be saved. The message "Movie title can be at most 150 characters." shall be shown. |
| FR-9 | If a movie with the same name is already on the list (case-insensitive comparison), it shall not be saved. The message "This movie is already on your list." shall be shown. |
| FR-10 | After a successful save, the message "Movie added to your list." shall be shown, the input field shall be cleared, and the recent movies list shall update without a full page reload. |
| FR-11 | The recent movies list shall show the 5 most recently added movies, newest first. |

### 3.3 Page 2: Find Movies

**Goal:** the user finds saved movies by typing part of the name.

**Page elements:**

- Page heading: "Find Movies"
- A text input labelled "Movie name"
- A "Find" button
- A results area that shows the matching movie names and the number of results

| ID | Requirement |
| :---- | :---- |
| FR-12 | The user shall be able to type a search text and click "Find" or press Enter. |
| FR-13 | The search shall return every movie whose name **contains** the search text, ignoring upper/lower case. Example: "star" matches "Star Wars". |
| FR-14 | Results shall be listed in alphabetical order. |
| FR-15 | The results area shall show the number of matches, for example "3 movies found". |
| FR-16 | If no movie matches, the message "No movies match your search." shall be shown. |
| FR-17 | If the search text is empty, no movies shall be listed. |
| FR-18 | Leading and trailing spaces in the search text shall be ignored. |

---

## 4\. Data Requirements

### 4.1 Table `movies`

| Column | Type | Rules |
| :---- | :---- | :---- |
| `id` | Integer | Primary key, auto-increment |
| `title` | Text (max 150) | Required, not empty, unique (case-insensitive) |
| `created_at` | Timestamp | Set automatically when the movie is saved |

The data must remain after the application is restarted.

---

## 5\. Interface Requirements (REST API)

All requests and responses use JSON.

### 5.1 Add a movie

`POST /api/movies`

Request body:

```json
{ "title": "Inception" }
```

| Case | Status | Response body |
| :---- | :---- | :---- |
| Saved | `201 Created` | `{ "id": 4, "title": "Inception", "created_at": "2026-12-11T18:00:00Z" }` |
| Empty title | `400 Bad Request` | `{ "error": "Please enter a movie title." }` |
| Title too long | `400 Bad Request` | `{ "error": "Movie title can be at most 150 characters." }` |
| Duplicate title | `409 Conflict` | `{ "error": "This movie is already on your list." }` |

### 5.2 Find movies

`GET /api/movies?name=<text>`

- `name` is optional. If it is missing or empty, all movies are returned.
- Response `200 OK`, sorted alphabetically by title:

```json
{
  "total": 2,
  "movies": [
    { "id": 2, "title": "Star Trek", "created_at": "2026-12-10T20:00:00Z" },
    { "id": 1, "title": "Star Wars", "created_at": "2026-12-10T19:30:00Z" }
  ]
}
```

### 5.3 Recent movies

`GET /api/movies/recent`

- Response `200 OK`: the 5 most recently added movies, newest first, in the same format as 5.2.

---

## 6\. Non-Functional Requirements

| ID | Requirement |
| :---- | :---- |
| NFR-1 | **Performance:** saving or searching shall respond within 1 second with up to 100 movies. |
| NFR-2 | **Usability:** each page shall be usable with the keyboard only (Tab to move, Enter to submit). Inputs shall have visible labels. |
| NFR-3 | **Security:** all database queries shall use parameterized statements (no SQL injection). Movie names shall be shown as plain text, never as HTML (no script injection). |
| NFR-4 | **Compatibility:** the pages shall work in the current versions of Chrome, Firefox, and Edge. |
| NFR-5 | **Maintainability:** frontend, backend, and database code shall be in separate folders. The README shall explain how to install, run, and test the system. |
| NFR-6 | **Error handling:** if the server cannot be reached, the page shall show "The server is not responding. Try again later." instead of failing silently. |

---

## 7\. Acceptance Criteria (Test Cases)

The testing agent shall turn these into automated tests.

| ID | Steps | Expected result |
| :---- | :---- | :---- |
| AC-1 | On Add Movie, enter "Inception" and click Save. | "Movie added to your list." is shown; "Inception" is at the top of the recent list. |
| AC-2 | Click Save with an empty field. | "Please enter a movie title." is shown; nothing is saved. |
| AC-3 | Add "Inception", then add "INCEPTION". | Second attempt shows "This movie is already on your list." |
| AC-4 | Enter a 151-character name. | "Movie title can be at most 150 characters." is shown. |
| AC-5 | Enter "   Up   " and save. | Saved as "Up" (spaces removed). |
| AC-6 | Add "Star Wars" and "Star Trek"; search "star". | Both are listed, alphabetically; "2 movies found". |
| AC-7 | Search "STAR". | Same result as AC-6 (case-insensitive). |
| AC-8 | Search "zzz999". | "No movies match your search." is shown. |
| AC-9 | Search with an empty field. | No movies are listed. |
| AC-10 | Add a movie named `<b>Bold</b>` and search for it. | The text is shown literally; it is not shown in bold. |
| AC-11 | Restart the application and search with an empty field. | Previously saved movies are still listed. |
| AC-12 | Use the navigation bar on each page. | Each link opens the correct page; the current page link is highlighted. |

---

## 8\. Out of Scope

The following are **not** part of this version:

- User accounts, login, or roles
- Editing or deleting movies
- Ratings, genres, release years, or any field other than the movie name
- Mobile-specific layouts
