#!/usr/bin/env python3
"""
Open Library Data Pipeline

A Python script that fetches book data from the Open Library API and generates
normalized CSV files for authors, books, and book subjects.
"""

import argparse
import csv
import json
import logging
import os
import re
import sys
import time
from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple

import requests


class OpenLibraryPipeline:
    """Main pipeline class for processing Open Library data."""
    
    def __init__(self, log_level: str = "INFO"):
        """Initialize the pipeline with logging configuration."""
        self.setup_logging(log_level)
        self.logger = logging.getLogger(__name__)
        
        # In-memory data structures
        self.authors: Dict[str, Dict] = {}  # author_key -> author data
        self.books: Dict[str, Dict] = {}    # work_key -> book data
        self.book_subjects: List[Dict] = []  # list of book_id, subject pairs
        
        # Counters for summary
        self.stats = {
            'fetched': 0,
            'authors_new': 0,
            'authors_existing': 0,
            'books_new': 0,
            'books_duplicate': 0,
            'skipped_missing_fields': 0,
            'subjects_created': 0
        }
        
    def setup_logging(self, log_level: str):
        """Configure logging with the specified level."""
        numeric_level = getattr(logging, log_level.upper(), None)
        if not isinstance(numeric_level, int):
            raise ValueError(f'Invalid log level: {log_level}')
            
        logging.basicConfig(
            level=numeric_level,
            format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        
    def create_handle(self, title: str) -> str:
        """Create a URL-friendly handle from a book title."""
        # Convert to lowercase and replace spaces with hyphens
        handle = re.sub(r'[^\w\s-]', '', title.lower())
        handle = re.sub(r'[\s_-]+', '-', handle)
        return handle.strip('-')
        
    def calculate_price(self, first_publish_year: Optional[int], edition_count: int) -> float:
        """Calculate book price based on age and edition count."""
        base_price = 10.0
        current_year = datetime.now().year
        
        if first_publish_year:
            decades_old = max(0, (current_year - first_publish_year) // 10)
            age_premium = decades_old * 2.0
        else:
            age_premium = 0.0
            
        edition_premium = edition_count * 1.0
        total_price = base_price + age_premium + edition_premium
        
        return min(total_price, 50.0)  # Cap at $50
        
    def fetch_books(self, search_term: str, limit: int) -> List[Dict]:
        """Fetch books from the Open Library API."""
        url = "https://openlibrary.org/search.json"
        params = {
            'q': search_term,
            'limit': limit,
            'fields': 'key,title,author_name,author_key,first_publish_year,edition_count,subject'
        }
        
        self.logger.info(f"Fetching books with search term: '{search_term}', limit: {limit}")
        
        try:
            response = requests.get(url, params=params, timeout=30)
            response.raise_for_status()
            data = response.json()
            
            books = data.get('docs', [])
            self.stats['fetched'] = len(books)
            self.logger.info(f"Successfully fetched {len(books)} books from API")
            
            return books
            
        except requests.exceptions.RequestException as e:
            self.logger.error(f"API request failed: {e}")
            raise
        except json.JSONDecodeError as e:
            self.logger.error(f"Failed to parse API response: {e}")
            raise
            
    def load_existing_data(self):
        """Load existing CSV files if they exist."""
        self.logger.info("Loading existing data from CSV files")
        
        # Load authors
        if os.path.exists('authors.csv'):
            with open('authors.csv', 'r', encoding='utf-8') as f:
                reader = csv.DictReader(f)
                for row in reader:
                    author_key = row['author_key']
                    self.authors[author_key] = {
                        'author_id': int(row['author_id']),
                        'author_key': author_key,
                        'name': row['name'],
                        'book_count': int(row['book_count'])
                    }
            self.logger.info(f"Loaded {len(self.authors)} existing authors")
            
        # Load books
        if os.path.exists('books.csv'):
            with open('books.csv', 'r', encoding='utf-8') as f:
                reader = csv.DictReader(f)
                for row in reader:
                    # Use handle as a fallback key if work key isn't available
                    book_key = row.get('url', '').replace('https://openlibrary.org', '') or row['handle']
                    self.books[book_key] = {
                        'book_id': int(row['book_id']),
                        'handle': row['handle'],
                        'title': row['title'],
                        'author_id': int(row['author_id']),
                        'author_key': row['author_key'],
                        'vendor': row['vendor'],
                        'price': float(row['price']),
                        'first_publish_year': int(row['first_publish_year']) if row['first_publish_year'] else None,
                        'edition_count': int(row['edition_count']),
                        'url': row['url']
                    }
            self.logger.info(f"Loaded {len(self.books)} existing books")
            
        # Load book subjects
        if os.path.exists('book_subjects.csv'):
            with open('book_subjects.csv', 'r', encoding='utf-8') as f:
                reader = csv.DictReader(f)
                self.book_subjects = [
                    {
                        'book_id': int(row['book_id']),
                        'subject': row['subject']
                    }
                    for row in reader
                ]
            self.logger.info(f"Loaded {len(self.book_subjects)} existing book-subject associations")
            
    def get_next_author_id(self) -> int:
        """Get the next available author ID."""
        if not self.authors:
            return 1
        return max(author['author_id'] for author in self.authors.values()) + 1
        
    def get_next_book_id(self) -> int:
        """Get the next available book ID."""
        if not self.books:
            return 1
        return max(book['book_id'] for book in self.books.values()) + 1
        
    def process_author(self, author_key: str, author_name: str) -> int:
        """Process an author and return their ID."""
        if author_key in self.authors:
            self.stats['authors_existing'] += 1
            self.logger.debug(f"Author already exists: {author_name} ({author_key})")
            return self.authors[author_key]['author_id']
            
        # Create new author
        author_id = self.get_next_author_id()
        self.authors[author_key] = {
            'author_id': author_id,
            'author_key': author_key,
            'name': author_name,
            'book_count': 0  # Will be updated when books are processed
        }
        
        self.stats['authors_new'] += 1
        self.logger.debug(f"Created new author: {author_name} ({author_key}) with ID {author_id}")
        return author_id
        
    def process_books(self, api_books: List[Dict]):
        """Process books from the API response."""
        self.logger.info("Processing books from API response")
        
        for api_book in api_books:
            # Check for required fields
            if not all(key in api_book for key in ['title', 'key']):
                self.logger.warning(f"Skipping book missing critical fields: {api_book}")
                self.stats['skipped_missing_fields'] += 1
                continue
                
            if not api_book.get('author_key') or not api_book.get('author_name'):
                self.logger.warning(f"Skipping book missing author info: {api_book.get('title')}")
                self.stats['skipped_missing_fields'] += 1
                continue
                
            work_key = api_book['key']
            
            # Check for duplicates
            if work_key in self.books:
                self.stats['books_duplicate'] += 1
                self.logger.debug(f"Duplicate book skipped: {api_book['title']}")
                continue
                
            # Process author (use first author if multiple)
            author_key = api_book['author_key'][0] if isinstance(api_book['author_key'], list) else api_book['author_key']
            author_name = api_book['author_name'][0] if isinstance(api_book['author_name'], list) else api_book['author_name']
            
            author_id = self.process_author(author_key, author_name)
            
            # Create book record
            book_id = self.get_next_book_id()
            title = api_book['title']
            handle = self.create_handle(title)
            first_publish_year = api_book.get('first_publish_year')
            edition_count = api_book.get('edition_count', 1)
            price = self.calculate_price(first_publish_year, edition_count)
            
            book_data = {
                'book_id': book_id,
                'handle': handle,
                'title': title,
                'author_id': author_id,
                'author_key': author_key,
                'vendor': 'Open Library',
                'price': price,
                'first_publish_year': first_publish_year,
                'edition_count': edition_count,
                'url': f'https://openlibrary.org{work_key}'
            }
            
            self.books[work_key] = book_data
            self.stats['books_new'] += 1
            
            # Update author book count
            self.authors[author_key]['book_count'] += 1
            
            # Process subjects
            subjects = api_book.get('subject', [])
            if subjects:
                for subject in subjects:
                    self.book_subjects.append({
                        'book_id': book_id,
                        'subject': subject
                    })
                    self.stats['subjects_created'] += 1
                    
            self.logger.debug(f"Processed book: {title} (ID: {book_id})")
            
    def save_csv_files(self):
        """Save data to CSV files."""
        self.logger.info("Saving data to CSV files")
        
        # Save authors.csv
        with open('authors.csv', 'w', newline='', encoding='utf-8') as f:
            fieldnames = ['author_id', 'author_key', 'name', 'book_count']
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            
            # Sort by author_id for consistent output
            sorted_authors = sorted(self.authors.values(), key=lambda x: x['author_id'])
            writer.writerows(sorted_authors)
            
        self.logger.info(f"Saved {len(self.authors)} authors to authors.csv")
        
        # Save books.csv
        with open('books.csv', 'w', newline='', encoding='utf-8') as f:
            fieldnames = ['book_id', 'handle', 'title', 'author_id', 'author_key', 
                         'vendor', 'price', 'first_publish_year', 'edition_count', 'url']
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            
            # Sort by book_id for consistent output
            sorted_books = sorted(self.books.values(), key=lambda x: x['book_id'])
            for book in sorted_books:
                # Format price to 2 decimal places
                book_copy = book.copy()
                book_copy['price'] = f"{book['price']:.2f}"
                writer.writerow(book_copy)
                
        self.logger.info(f"Saved {len(self.books)} books to books.csv")
        
        # Save book_subjects.csv
        with open('book_subjects.csv', 'w', newline='', encoding='utf-8') as f:
            fieldnames = ['book_id', 'subject']
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            
            # Sort by book_id, then subject for consistent output
            sorted_subjects = sorted(self.book_subjects, key=lambda x: (x['book_id'], x['subject']))
            writer.writerows(sorted_subjects)
            
        self.logger.info(f"Saved {len(self.book_subjects)} book-subject associations to book_subjects.csv")
        
    def print_summary(self):
        """Print a summary of the pipeline execution."""
        print("\nPipeline Summary:")
        print(f"- Fetched: {self.stats['fetched']} books from API")
        print(f"- Authors: {self.stats['authors_new']} new, {self.stats['authors_existing']} existing (deduplicated)")
        print(f"- Books: {self.stats['books_new']} new, {self.stats['books_duplicate']} duplicates skipped")
        print(f"- Skipped: {self.stats['skipped_missing_fields']} records with missing critical fields")
        print(f"- Subjects: {self.stats['subjects_created']} subject associations created")
        
    def run(self, search_term: str, limit: int):
        """Run the complete pipeline."""
        self.logger.info("Starting Open Library data pipeline")
        start_time = time.time()
        
        try:
            # Load existing data
            self.load_existing_data()
            
            # Fetch new data from API
            api_books = self.fetch_books(search_term, limit)
            
            # Process the data
            self.process_books(api_books)
            
            # Save to CSV files
            self.save_csv_files()
            
            # Print summary
            self.print_summary()
            
            elapsed_time = time.time() - start_time
            self.logger.info(f"Pipeline completed successfully in {elapsed_time:.2f} seconds")
            
        except Exception as e:
            self.logger.error(f"Pipeline failed: {e}")
            raise


def main():
    """Main entry point for the script."""
    parser = argparse.ArgumentParser(
        description="Open Library Data Pipeline - Extract and transform book data into CSV files"
    )
    parser.add_argument(
        '--search',
        default='horses',
        help='Search term to use (default: horses)'
    )
    parser.add_argument(
        '--limit',
        type=int,
        default=20,
        help='Number of records to fetch (default: 20)'
    )
    parser.add_argument(
        '--log-level',
        choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'],
        default='INFO',
        help='Logging verbosity level (default: INFO)'
    )
    
    args = parser.parse_args()
    
    try:
        pipeline = OpenLibraryPipeline(log_level=args.log_level)
        pipeline.run(args.search, args.limit)
        
    except KeyboardInterrupt:
        print("\nPipeline interrupted by user")
        sys.exit(1)
    except Exception as e:
        print(f"Pipeline failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()