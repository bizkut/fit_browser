from flask import Flask, jsonify, request, send_from_directory, render_template_string
from flask_cors import CORS
import sqlite3
import requests
from bs4 import BeautifulSoup
import re
import os
import threading
import time
from datetime import datetime
import aiohttp
import asyncio

app = Flask(__name__, static_folder='../frontend', static_url_path='')
CORS(app)

# Use environment variables for Docker compatibility
DATABASE = os.environ.get('DATABASE_PATH', 'fitgirl.db')
BASE_URL = 'https://fitgirl-repacks.site'
DOWNLOADS_DIR = os.environ.get('DOWNLOADS_DIR', 'downloads')

# Ensure downloads directory exists
os.makedirs(DOWNLOADS_DIR, exist_ok=True)

def get_db():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    cursor = conn.cursor()
    
    # Categories table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            slug TEXT UNIQUE,
            count INTEGER DEFAULT 0,
            last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    # Posts/Games table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            slug TEXT UNIQUE,
            link TEXT,
            content TEXT,
            excerpt TEXT,
            featured_image TEXT,
            categories TEXT,
            date_published TIMESTAMP,
            date_modified TIMESTAMP,
            last_fetched TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    # Download links table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS download_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_id INTEGER,
            url TEXT,
            filename TEXT,
            status TEXT DEFAULT 'pending',
            local_path TEXT,
            file_size INTEGER,
            added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            downloaded_at TIMESTAMP,
            FOREIGN KEY (post_id) REFERENCES posts (id)
        )
    ''')
    
    # Download jobs table for background tracking
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS download_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_id INTEGER,
            status TEXT DEFAULT 'pending',
            total_links INTEGER,
            completed_links INTEGER DEFAULT 0,
            started_at TIMESTAMP,
            completed_at TIMESTAMP,
            FOREIGN KEY (post_id) REFERENCES posts (id)
        )
    ''')
    
    conn.commit()
    conn.close()

def fetch_categories():
    """Fetch categories from the original website"""
    try:
        response = requests.get(f'{BASE_URL}/wp-json/wp/v2/categories', timeout=30)
        if response.status_code == 200:
            categories = response.json()
            conn = get_db()
            cursor = conn.cursor()
            
            for cat in categories:
                cursor.execute('''
                    INSERT OR REPLACE INTO categories (id, name, slug, count, last_updated)
                    VALUES (?, ?, ?, ?, ?)
                ''', (cat['id'], cat['name'], cat['slug'], cat['count'], datetime.now()))
            
            conn.commit()
            conn.close()
            return categories
    except Exception as e:
        print(f"Error fetching categories: {e}")
    return []

def fetch_posts(per_page=50, page=1):
    """Fetch posts from the original website"""
    try:
        response = requests.get(
            f'{BASE_URL}/wp-json/wp/v2/posts',
            params={'per_page': per_page, 'page': page},
            timeout=30
        )
        if response.status_code == 200:
            posts = response.json()
            conn = get_db()
            cursor = conn.cursor()
            
            for post in posts:
                # Extract featured image if available
                featured_image = ''
                if '_embedded' in post and 'wp:featuredmedia' in post['_embedded']:
                    if post['_embedded']['wp:featuredmedia']:
                        featured_image = post['_embedded']['wp:featuredmedia'][0].get('source_url', '')
                
                # Get category names
                categories = ', '.join(str(c) for c in post.get('categories', []))
                
                cursor.execute('''
                    INSERT OR REPLACE INTO posts 
                    (id, title, slug, link, content, excerpt, featured_image, categories, date_published, date_modified, last_fetched)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (
                    post['id'],
                    post['title']['rendered'],
                    post['slug'],
                    post['link'],
                    post['content']['rendered'],
                    post['excerpt']['rendered'],
                    featured_image,
                    categories,
                    post['date_gmt'],
                    post['modified_gmt'],
                    datetime.now()
                ))
            
            conn.commit()
            conn.close()
            return posts
    except Exception as e:
        print(f"Error fetching posts: {e}")
    return []

def extract_fuckingfast_links(html_content):
    """Extract fuckingfast.co links from HTML content"""
    pattern = r'https?://fuckingfast\.co/[^\s"\'<>]+'
    links = re.findall(pattern, html_content)
    return list(set(links))  # Remove duplicates

def fetch_post_details(post_id):
    """Fetch detailed post content including download links"""
    try:
        # First check database
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM posts WHERE id = ?', (post_id,))
        post = cursor.fetchone()
        
        if post:
            # Fetch fresh data from website
            response = requests.get(f'{BASE_URL}/wp-json/wp/v2/posts/{post_id}', timeout=30)
            if response.status_code == 200:
                fresh_post = response.json()
                
                # Update database with fresh content
                cursor.execute('''
                    UPDATE posts SET content = ?, excerpt = ?, last_fetched = ?
                    WHERE id = ?
                ''', (
                    fresh_post['content']['rendered'],
                    fresh_post['excerpt']['rendered'],
                    datetime.now(),
                    post_id
                ))
                conn.commit()
                
                # Extract fuckingfast links
                links = extract_fuckingfast_links(fresh_post['content']['rendered'])
                
                # Save download links to database
                cursor.execute('DELETE FROM download_links WHERE post_id = ?', (post_id,))
                for link in links:
                    filename = link.split('#')[-1] if '#' in link else link.split('/')[-1]
                    cursor.execute('''
                        INSERT INTO download_links (post_id, url, filename, status)
                        VALUES (?, ?, ?, 'pending')
                    ''', (post_id, link, filename))
                
                conn.commit()
                
                # Return updated post with links info
                post_dict = dict(post)
                post_dict['content'] = fresh_post['content']['rendered']
                post_dict['excerpt'] = fresh_post['excerpt']['rendered']
                post_dict['download_links'] = links
                post_dict['has_downloads'] = len(links) > 0
                
                conn.close()
                return post_dict
        
        conn.close()
        return None
    except Exception as e:
        print(f"Error fetching post details: {e}")
        return None

async def download_file(session, url, filepath):
    """Download a single file asynchronously"""
    try:
        async with session.get(url, timeout=600) as response:
            if response.status == 200:
                with open(filepath, 'wb') as f:
                    while True:
                        chunk = await response.content.read(8192)
                        if not chunk:
                            break
                        f.write(chunk)
                return True
    except Exception as e:
        print(f"Error downloading {url}: {e}")
    return False

async def download_all_files(post_id, links):
    """Download all files for a post in background"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Create download job
    cursor.execute('''
        INSERT INTO download_jobs (post_id, status, total_links, started_at)
        VALUES (?, 'running', ?, ?)
    ''', (post_id, len(links), datetime.now()))
    job_id = cursor.lastrowid
    conn.commit()
    
    # Create post-specific download directory
    post_dir = os.path.join(DOWNLOADS_DIR, str(post_id))
    os.makedirs(post_dir, exist_ok=True)
    
    completed = 0
    async with aiohttp.ClientSession() as session:
        tasks = []
        for i, link in enumerate(links):
            filename = link.split('#')[-1] if '#' in link else link.split('/')[-1]
            # Clean filename
            filename = re.sub(r'[^\w\.\-]', '_', filename)
            filepath = os.path.join(post_dir, filename)
            
            task = download_file(session, link, filepath)
            tasks.append(task)
        
        results = await asyncio.gather(*tasks)
        
        # Update database with results
        for i, success in enumerate(results):
            link = links[i]
            filename = link.split('#')[-1] if '#' in link else link.split('/')[-1]
            filename = re.sub(r'[^\w\.\-]', '_', filename)
            filepath = os.path.join(post_dir, filename)
            
            status = 'completed' if success else 'failed'
            cursor.execute('''
                UPDATE download_links SET status = ?, local_path = ?, downloaded_at = ?
                WHERE post_id = ? AND url = ?
            ''', (status, filepath if success else None, datetime.now() if success else None, post_id, link))
            
            if success:
                completed += 1
    
    # Update job status
    cursor.execute('''
        UPDATE download_jobs SET status = ?, completed_links = ?, completed_at = ?
        WHERE id = ?
    ''', ('completed' if completed == len(links) else 'partial', completed, datetime.now(), job_id))
    
    conn.commit()
    conn.close()

def start_download_background(post_id, links):
    """Start download in background thread"""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(download_all_files(post_id, links))
    loop.close()

@app.route('/')
def index():
    return send_from_directory(app.static_folder, 'index.html')

@app.route('/api/categories')
def get_categories():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM categories ORDER BY name')
    categories = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return jsonify(categories)

@app.route('/api/posts')
def get_posts():
    category = request.args.get('category')
    search = request.args.get('search')
    page = int(request.args.get('page', 1))
    per_page = int(request.args.get('per_page', 20))
    
    conn = get_db()
    cursor = conn.cursor()
    
    query = 'SELECT * FROM posts WHERE 1=1'
    params = []
    
    if category:
        query += ' AND categories LIKE ?'
        params.append(f'%{category}%')
    
    if search:
        query += ' AND (title LIKE ? OR excerpt LIKE ?)'
        search_term = f'%{search}%'
        params.extend([search_term, search_term])
    
    query += ' ORDER BY date_published DESC LIMIT ? OFFSET ?'
    params.extend([per_page, (page - 1) * per_page])
    
    cursor.execute(query, params)
    posts = [dict(row) for row in cursor.fetchall()]
    
    # Get total count
    count_query = 'SELECT COUNT(*) FROM posts WHERE 1=1'
    count_params = []
    if category:
        count_query += ' AND categories LIKE ?'
        count_params.append(f'%{category}%')
    if search:
        count_query += ' AND (title LIKE ? OR excerpt LIKE ?)'
        count_params.extend([search_term, search_term])
    
    cursor.execute(count_query, count_params)
    total = cursor.fetchone()[0]
    
    conn.close()
    
    return jsonify({
        'posts': posts,
        'total': total,
        'page': page,
        'per_page': per_page
    })

@app.route('/api/post/<int:post_id>')
def get_post(post_id):
    post = fetch_post_details(post_id)
    if post:
        return jsonify(post)
    return jsonify({'error': 'Post not found'}), 404

@app.route('/api/post/<int:post_id>/download', methods=['POST'])
def start_download(post_id):
    """Start downloading all fuckingfast.co links for a post"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Check if links exist
    cursor.execute('SELECT url FROM download_links WHERE post_id = ?', (post_id,))
    links = [row[0] for row in cursor.fetchall()]
    
    if not links:
        # Try to fetch from website
        post = fetch_post_details(post_id)
        if post and post.get('download_links'):
            links = post['download_links']
    
    conn.close()
    
    if not links:
        return jsonify({'error': 'No download links available', 'enabled': False}), 400
    
    # Start background download
    thread = threading.Thread(target=start_download_background, args=(post_id, links))
    thread.daemon = True
    thread.start()
    
    return jsonify({'message': 'Download started', 'total_links': len(links)})

@app.route('/api/post/<int:post_id>/download-status')
def download_status(post_id):
    """Get download status for a post"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Get job status
    cursor.execute('''
        SELECT * FROM download_jobs WHERE post_id = ? ORDER BY id DESC LIMIT 1
    ''', (post_id,))
    job = cursor.fetchone()
    
    # Get individual link statuses
    cursor.execute('''
        SELECT status, COUNT(*) as count FROM download_links 
        WHERE post_id = ? GROUP BY status
    ''', (post_id,))
    link_statuses = {row['status']: row['count'] for row in cursor.fetchall()}
    
    conn.close()
    
    if job:
        return jsonify({
            'job_status': dict(job),
            'link_statuses': link_statuses
        })
    
    return jsonify({'job_status': None, 'link_statuses': link_statuses})

@app.route('/api/downloads/<int:post_id>/<path:filename>')
def download_file_local(post_id, filename):
    """Serve downloaded files"""
    filepath = os.path.join(DOWNLOADS_DIR, str(post_id), filename)
    if os.path.exists(filepath):
        return send_from_directory(os.path.join(DOWNLOADS_DIR, str(post_id)), filename, as_attachment=True)
    return jsonify({'error': 'File not found'}), 404

@app.route('/api/refresh-data', methods=['POST'])
def refresh_data():
    """Manually trigger data refresh from website"""
    try:
        # Fetch categories
        fetch_categories()
        
        # Fetch recent posts (first few pages)
        for page in range(1, 4):
            fetch_posts(per_page=50, page=page)
            time.sleep(1)  # Be nice to the server
        
        return jsonify({'message': 'Data refreshed successfully'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

if __name__ == '__main__':
    # Initialize database
    init_db()
    
    # Initial data fetch
    print("Fetching initial data from website...")
    fetch_categories()
    for page in range(1, 4):
        fetch_posts(per_page=50, page=page)
        time.sleep(1)
    print("Initial data fetch complete!")
    
    # Start server
    app.run(debug=False, host='0.0.0.0', port=8080, threaded=True)
