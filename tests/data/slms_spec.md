# Software Requirements Specification

## Simple Library Management System (SLMS)

**Version:** 1.0 **Purpose:** Input requirement for the CM6453 distributed multi-agent development platform.

---

## 1\. Introduction

### 1.1 Purpose

This document gives the requirements for a small web-based library management system. The system lets library staff record book titles and search for them. It is written as the requirement that the master agent will analyze, decompose, and give to the frontend, backend, database, and testing agents.

### 1.2 Scope

The system has **exactly two pages**:

1. **Add Book page**: enter book names and save them.  
2. **Search Book page**: search the saved book names.

Anything not listed in this document is out of scope (see Section 8).

### 1.3 Definitions

| Term | Meaning |
| :---- | :---- |
| Book | A record holding one book name (title). |
| Title | The name of the book, as typed by the user. |
| User | Any person using the system. There are no user roles or logins. |

---

## 2\. Overall Description

### 2.1 Product Perspective

A stand-alone web application with three layers:

- **Frontend:** two HTML pages (Add Book, Search Book) with a shared navigation bar.  
- **Backend:** a REST API that saves and searches books.  
- **Database:** one table that stores the books.

### 2.2 Users

One kind of user: library staff using a desktop web browser. No authentication is required.

### 2.3 Technology Constraints

- The application must run on a local machine with one start command (documented in the README).  
- The team may choose the language and framework (for example Node.js/Express, Python/Flask, or Java/Spring Boot).  
- The database must be a file-based or embedded database such as SQLite, so no separate database server is needed.  
- The frontend may be plain HTML/CSS/JavaScript or a frontend framework.  
- The code must be kept in the team's GitHub repository.

---

## 3\. Functional Requirements

### 3.1 Navigation (both pages)

| ID | Requirement |
| :---- | :---- |
| FR-1 | Both pages shall show a navigation bar with two links: "Add Book" and "Search Books". |
| FR-2 | The link of the current page shall be visibly highlighted. |
| FR-3 | Opening the application root URL (`/`) shall show the Add Book page. |

### 3.2 Page 1: Add Book

**Goal:** the user types a book name and saves it.

**Page elements:**

- Page heading: "Add a Book"  
- A text input labelled "Book name"  
- A "Save" button  
- A message area for success and error messages  
- A list of the 10 most recently added books (newest first)

| ID | Requirement |
| :---- | :---- |
| FR-4 | The user shall be able to type a book name into the "Book name" field. |
| FR-5 | When the user clicks "Save" or presses Enter, the system shall save the book name. |
| FR-6 | Leading and trailing spaces shall be removed from the book name before saving. |
| FR-7 | An empty book name (or one with only spaces) shall not be saved. The message "Book name cannot be empty." shall be shown. |
| FR-8 | A book name longer than 200 characters shall not be saved. The message "Book name must be 200 characters or fewer." shall be shown. |
| FR-9 | If a book with the same name already exists (case-insensitive comparison), it shall not be saved. The message "This book already exists." shall be shown. |
| FR-10 | After a successful save, the message "Book saved." shall be shown, the input field shall be cleared, and the recent books list shall update without a full page reload. |
| FR-11 | The recent books list shall show the 10 most recently added books, newest first. |

### 3.3 Page 2: Search Books

**Goal:** the user finds saved books by typing part of the name.

**Page elements:**

- Page heading: "Search Books"  
- A text input labelled "Search"  
- A "Search" button  
- A results area that shows the matching book names and the number of results

| ID | Requirement |
| :---- | :---- |
| FR-12 | The user shall be able to type a search text and click "Search" or press Enter. |
| FR-13 | The search shall return every book whose name **contains** the search text, ignoring upper/lower case. Example: "harry" matches "Harry Potter and the Philosopher's Stone". |
| FR-14 | Results shall be listed in alphabetical order. |
| FR-15 | The results area shall show the number of matches, for example "3 books found". |
| FR-16 | If no book matches, the message "No books found." shall be shown. |
| FR-17 | If the search text is empty, no books shall be listed&nbsp; |
| FR-18 | Leading and trailing spaces in the search text shall be ignored. |

---

## 4\. Data Requirements

### 4.1 Table `books`

| Column | Type | Rules |
| :---- | :---- | :---- |
| `id` | Integer | Primary key, auto-increment |
| `title` | Text (max 200\) | Required, not empty, unique (case-insensitive) |
| `created_at` | Timestamp | Set automatically when the book is saved |

The data must remain after the application is restarted.

---

## 5\. Interface Requirements (REST API)

All requests and responses use JSON.

### 5.1 Add a book

`POST /api/books`

Request body:

```json
{ "title": "Clean Code" }
```

&nbsp;

| Case | Status | Response body |
| :---- | :---- | :---- |
| Saved | `201 Created` | `{ "id": 7, "title": "Clean Code", "created_at": "2026-12-10T10:15:00Z" }` |
| Empty title | `400 Bad Request` | `{ "error": "Book name cannot be empty." }` |
| Title too long | `400 Bad Request` | `{ "error": "Book name must be 200 characters or fewer." }` |
| Duplicate title | `409 Conflict` | `{ "error": "This book already exists." }` |

### 5.2 Search books

`GET /api/books?search=<text>`

- `search` is optional. If it is missing or empty, all books are returned.  
- Response `200 OK`, sorted alphabetically by title:

```json
{
  "count": 2,
  "books": [
    { "id": 3, "title": "Clean Architecture", "created_at": "2026-12-09T09:00:00Z" },
    { "id": 7, "title": "Clean Code", "created_at": "2026-12-10T10:15:00Z" }
  ]
}
```

### 5.3 Recent books

`GET /api/books/recent`

- Response `200 OK`: the 3 most recently added books, newest first, in the same format as 5.2.

---

## 6\. Non-Functional Requirements

| ID | Requirement |
| :---- | :---- |
| NFR-1 | **Performance:** saving or searching shall respond within 1 second with up to 100 books. |
| NFR-2 | **Usability:** each page shall be usable with the keyboard only (Tab to move, Enter to submit). Inputs shall have visible labels. |
| NFR-3 | **Security:** all database queries shall use parameterized statements (no SQL injection). Book names shall be shown as plain text, never as HTML (no script injection). |
| NFR-4 | **Compatibility:** the pages shall work in the current versions of Chrome, Firefox, and Edge. |
| NFR-5 | **Maintainability:** frontend, backend, and database code shall be in separate folders. The README shall explain how to install, run, and test the system. |
| NFR-6 | **Error handling:** if the server cannot be reached, the page shall show "Server error, please try again." instead of failing silently. |

---

## 7\. Acceptance Criteria (Test Cases)

The testing agent shall turn these into automated tests.

| ID | Steps | Expected result |
| :---- | :---- | :---- |
| AC-1 | On Add Book, enter "Clean Code" and click Save. | "Book saved." is shown; "Clean Code" is at the top of the recent list. |
| AC-2 | Click Save with an empty field. | "Book name cannot be empty." is shown; nothing is saved. |
| AC-3 | Add "Clean Code", then add "clean code". | Second attempt shows "This book already exists." |
| AC-4 | Enter a 201-character name. | "Book name must be 200 characters or fewer." is shown. |
| AC-5 | Enter "  Dune  " and save. | Saved as "Dune" (spaces removed). |
| AC-6 | Add "Clean Code" and "Clean Architecture"; search "clean". | Both are listed, alphabetically; "2 books found". |
| AC-7 | Search "CLEAN". | Same result as AC-6 (case-insensitive). |
| AC-8 | Search "xyz123". | "No books found." is shown. |
| AC-9 | Search with an empty field. | No  books are listed. |
| AC-10 | Add a book named `<script>alert(1)</script>` and search for it. | The text is shown literally; no script runs. |
| AC-11 | Restart the application and search with an empty field. | Previously saved books are still listed. |
| AC-12 | Use the navigation bar on each page. | Each link opens the correct page; the current page link is highlighted. |

---

## 8\. Out of Scope

The following are **not** part of this version:

- User accounts, login, or roles  
- Editing or deleting books  
- Authors, ISBN, categories, or any field other than the book name  
- Borrowing, returning, members, or due dates  
- Mobile-specific layouts

---

## 9\. Suggested Task Breakdown (for reference only)

The master agent should do its own decomposition. This list only shows the expected size of the work.

| Area | Tasks |
| :---- | :---- |
| Database | Create `books` table with unique case-insensitive title; seed script with sample books |
| Backend | `POST /api/books` with validation; `GET /api/books?search=`; `GET /api/books/recent`; error handling |
| Frontend | Shared navigation bar; Add Book page; Search Books page; messages and result display |
| Testing | API tests for Section 5; UI or end-to-end tests for Section 7 |
| Integration / Docs | Connect layers; single start command; README |

&nbsp;