# Software Requirements Specification
## Simple Contact Book (SCB)

### 3.1 Navigation
| ID | Requirement |
| :---- | :---- |
| FR-1 | Both pages shall show a navigation bar with two links: "New Contact" and "Find Contacts". |

### 3.2 Page 1: New Contact
**Page elements:**
- Page title: "Add a Contact"
- A text field labeled "Full name"
- An "Add" button
- A list of the 5 most recent contacts (newest first)

| ID | Requirement |
| :---- | :---- |
| FR-4 | An empty name shall not be saved. The message "Name is required." shall be shown. |
| FR-5 | A name longer than 100 characters shall not be saved. The message "Name is too long." shall be shown. |
| FR-6 | A duplicate name (case-insensitive) shall not be saved. The message "Contact already exists." shall be shown. |
| FR-7 | After a successful save the message "Contact added." shall be shown. |

### 3.3 Page 2: Find Contacts
**Page elements:**
- Page heading: "Find Contacts"
- A text input labelled "Name contains"
- A "Find" button

| ID | Requirement |
| :---- | :---- |
| FR-8 | The number of matches shall be shown, e.g. "4 contacts found". |
| FR-9 | If nothing matches, show "No contacts found." |
| FR-10 | If the search text is empty, no contacts are shown. |

## 6. Non-Functional
| NFR-1 | If the server is down, the page shall show "Cannot connect to server." |

## 7. Acceptance Criteria
| ID | Steps | Expected result |
| :---- | :---- | :---- |
| AC-1 | On New Contact, type "Ada Lovelace" and click Add. | "Contact added." is shown; "Ada Lovelace" is at the top of the recent list. |
| AC-2 | Add "Alan Turing" twice. | Second attempt shows "Contact already exists." |
| AC-3 | Find "ada". | "1 contacts found" |
| AC-4 | Type a 101-character name. | "Name is too long." is shown. |
