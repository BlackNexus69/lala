import logging
import sqlite3
import requests
import asyncio
import os
import aiohttp
import time
import zipfile
import io
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes, MessageHandler, filters
from datetime import datetime, timedelta
import json

# Configure logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Configuration
BOT_TOKEN = "7216255079:AAESgFa8k5WbxYxrHLFxlSMcZ05AH0Q6BaE"
API_URL = "http://206.189.214.238:8080/search"
GROUP_ID = -1002740434382
ADMIN_CHAT_ID = 8005797405
OWNER_USERNAME = "Nexusxroot"
WHITELISTED_GROUPS = [-1002740434382]
ADMINS = [8005797405]

# Rate limiting configuration
API_RATE_LIMIT = 60  # 60 seconds between API requests for /free
api_last_request_time = 0
api_request_queue = asyncio.Queue()
processing_queue = False

# Premium user rate limit
PREMIUM_RATE_LIMIT = 5  # 5 seconds between premium searches
premium_user_last_request = {}

# Database setup
class Database:
    def __init__(self):
        self.conn = sqlite3.connect('osint_bot.db', check_same_thread=False)
        self.create_tables()
    
    def create_tables(self):
        cursor = self.conn.cursor()
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                is_premium INTEGER DEFAULT 0,
                points INTEGER DEFAULT 0,
                searches_today INTEGER DEFAULT 0,
                last_search_date TEXT,
                join_date TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS whitelisted_groups (
                group_id INTEGER PRIMARY KEY,
                group_name TEXT,
                added_by INTEGER,
                added_date TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS search_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                keyword TEXT,
                results_count INTEGER,
                file_size_kb REAL,
                search_date TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                added_by INTEGER,
                added_date TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS free_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                keyword TEXT,
                chat_id INTEGER,
                message_id INTEGER,
                status TEXT DEFAULT 'pending',
                added_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                completed_time TIMESTAMP
            )
        ''')
        
        self.conn.commit()
    
    def add_user(self, user_id, username):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT OR IGNORE INTO users (user_id, username) 
            VALUES (?, ?)
        ''', (user_id, username))
        self.conn.commit()
    
    def get_user(self, user_id):
        cursor = self.conn.cursor()
        cursor.execute('SELECT * FROM users WHERE user_id = ?', (user_id,))
        return cursor.fetchone()
    
    def update_user_search(self, user_id):
        cursor = self.conn.cursor()
        today = datetime.now().date().isoformat()
        
        user = self.get_user(user_id)
        if user:
            last_search_date = user[5] if user[5] else None
            
            if last_search_date == today:
                cursor.execute('''
                    UPDATE users 
                    SET searches_today = searches_today + 1 
                    WHERE user_id = ?
                ''', (user_id,))
            else:
                cursor.execute('''
                    UPDATE users 
                    SET searches_today = 1, last_search_date = ? 
                    WHERE user_id = ?
                ''', (today, user_id))
            
            self.conn.commit()
    
    def get_today_searches(self, user_id):
        cursor = self.conn.cursor()
        cursor.execute('SELECT searches_today FROM users WHERE user_id = ?', (user_id,))
        result = cursor.fetchone()
        return result[0] if result else 0
    
    def add_whitelisted_group(self, group_id, group_name, added_by):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT OR REPLACE INTO whitelisted_groups (group_id, group_name, added_by)
            VALUES (?, ?, ?)
        ''', (group_id, group_name, added_by))
        self.conn.commit()
    
    def get_whitelisted_groups(self):
        cursor = self.conn.cursor()
        cursor.execute('SELECT * FROM whitelisted_groups')
        return cursor.fetchall()
    
    def is_group_whitelisted(self, group_id):
        cursor = self.conn.cursor()
        cursor.execute('SELECT 1 FROM whitelisted_groups WHERE group_id = ?', (group_id,))
        return cursor.fetchone() is not None
    
    def add_search_history(self, user_id, keyword, results_count, file_size_kb):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT INTO search_history (user_id, keyword, results_count, file_size_kb)
            VALUES (?, ?, ?, ?)
        ''', (user_id, keyword, results_count, file_size_kb))
        self.conn.commit()
    
    def add_paid_user(self, user_id, points):
        cursor = self.conn.cursor()
        cursor.execute('''
            UPDATE users 
            SET is_premium = 1, points = points + ? 
            WHERE user_id = ?
        ''', (points, user_id))
        self.conn.commit()
    
    def add_admin(self, user_id, username, added_by):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT OR REPLACE INTO admins (user_id, username, added_by)
            VALUES (?, ?, ?)
        ''', (user_id, username, added_by))
        self.conn.commit()
    
    def get_admins(self):
        cursor = self.conn.cursor()
        cursor.execute('SELECT * FROM admins')
        return cursor.fetchall()
    
    def is_admin(self, user_id):
        cursor = self.conn.cursor()
        cursor.execute('SELECT 1 FROM admins WHERE user_id = ?', (user_id,))
        return cursor.fetchone() is not None
    
    def add_to_free_queue(self, user_id, keyword, chat_id, message_id):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT INTO free_queue (user_id, keyword, chat_id, message_id)
            VALUES (?, ?, ?, ?)
        ''', (user_id, keyword, chat_id, message_id))
        self.conn.commit()
        return cursor.lastrowid
    
    def get_next_free_request(self):
        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT * FROM free_queue 
            WHERE status = 'pending' 
            ORDER BY added_time ASC 
            LIMIT 1
        ''')
        return cursor.fetchone()
    
    def update_queue_status(self, queue_id, status):
        cursor = self.conn.cursor()
        current_time = datetime.now().isoformat()
        if status == 'completed':
            cursor.execute('''
                UPDATE free_queue SET status = ?, completed_time = ? WHERE id = ?
            ''', (status, current_time, queue_id))
        else:
            cursor.execute('''
                UPDATE free_queue SET status = ? WHERE id = ?
            ''', (status, queue_id))
        self.conn.commit()
    
    def get_queue_position(self, user_id):
        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT COUNT(*) FROM free_queue 
            WHERE status = 'pending' 
            AND added_time < (
                SELECT added_time FROM free_queue 
                WHERE user_id = ? AND status = 'pending' 
                ORDER BY added_time DESC LIMIT 1
            )
        ''', (user_id,))
        result = cursor.fetchone()
        return result[0] + 1 if result else 1
    
    def get_queue_stats(self):
        cursor = self.conn.cursor()
        cursor.execute('SELECT COUNT(*) FROM free_queue WHERE status = "pending"')
        pending = cursor.fetchone()[0]
        cursor.execute('SELECT COUNT(*) FROM free_queue WHERE status = "processing"')
        processing = cursor.fetchone()[0]
        cursor.execute('SELECT COUNT(*) FROM free_queue WHERE status = "completed"')
        completed = cursor.fetchone()[0]
        return pending, processing, completed

# Initialize database
db = Database()

# Add default admin
db.add_admin(ADMIN_CHAT_ID, "Owner", ADMIN_CHAT_ID)

class AdvancedAPIClient:
    @staticmethod
    async def search_keyword_async(keyword):
        """Advanced async API call with comprehensive error handling"""
        try:
            timeout = aiohttp.ClientTimeout(total=180)  # 3 minutes timeout for large files
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(f"{API_URL}?url={keyword}") as response:
                    if response.status == 200:
                        data = await response.json()
                        logger.info(f"API Response: {data.get('status', 'unknown')}, Time: {data.get('time_taken_seconds', 0)}s")
                        return data
                    else:
                        logger.error(f"API returned status: {response.status}")
                        return None
        except asyncio.TimeoutError:
            logger.error("API request timed out (180 seconds)")
            return None
        except aiohttp.ClientError as e:
            logger.error(f"API Client Error: {e}")
            return None
        except Exception as e:
            logger.error(f"API Error: {e}")
            return None
    
    @staticmethod
    def search_keyword_sync(keyword):
        """Sync API call with retry mechanism"""
        try:
            response = requests.get(f"{API_URL}?url={keyword}", timeout=120)
            if response.status_code == 200:
                data = response.json()
                logger.info(f"API Sync Response: {data.get('status', 'unknown')}, Time: {data.get('time_taken_seconds', 0)}s")
                return data
            else:
                logger.error(f"API returned status: {response.status_code}")
                return None
        except requests.exceptions.Timeout:
            logger.error("API sync request timed out (120 seconds)")
            return None
        except requests.exceptions.RequestException as e:
            logger.error(f"API Request Error: {e}")
            return None
        except Exception as e:
            logger.error(f"API Error: {e}")
            return None
    
    @staticmethod
    async def download_file_async(download_url):
        """Download file from API with progress tracking"""
        try:
            full_url = f"http://206.189.214.238:8080{download_url}"
            timeout = aiohttp.ClientTimeout(total=300)  # 5 minutes for large files
            
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(full_url) as response:
                    if response.status == 200:
                        content = await response.read()
                        return content
                    else:
                        logger.error(f"Download failed with status: {response.status}")
                        return None
        except Exception as e:
            logger.error(f"Download error: {e}")
            return None

def extract_and_limit_results(zip_content, max_results=10):
    """Extract results from zip and limit to max_results for free users"""
    try:
        # Create in-memory zip file
        zip_buffer = io.BytesIO(zip_content)
        
        with zipfile.ZipFile(zip_buffer, 'r') as zip_file:
            # Get list of files
            file_list = zip_file.namelist()
            
            # Look for text files
            text_files = [f for f in file_list if f.endswith('.txt')]
            
            if not text_files:
                return None, 0
            
            # Read the first text file
            with zip_file.open(text_files[0]) as f:
                content = f.read().decode('utf-8', errors='ignore')
            
            # Parse the content to count results
            lines = content.split('\n')
            
            # Count actual results (lines with URL: pattern)
            total_results = 0
            for line in lines:
                if line.startswith('URL:'):
                    total_results += 1
            
            # If total results <= max_results, return all
            if total_results <= max_results:
                return content, total_results
            
            # Otherwise, limit to max_results
            limited_content = []
            result_count = 0
            current_result = []
            
            for line in lines:
                if line.startswith('URL:'):
                    if result_count >= max_results:
                        break
                    if current_result and result_count < max_results:
                        limited_content.extend(current_result)
                        result_count += 1
                    current_result = [line]
                elif current_result and result_count < max_results:
                    current_result.append(line)
            
            # Add the last result if we haven't reached max
            if current_result and result_count < max_results:
                limited_content.extend(current_result)
                result_count += 1
            
            # Add footer with limit information
            limited_content.append(f"\n\n{'='*60}")
            limited_content.append(f"FREE USER LIMIT: {max_results}/{total_results} RESULTS")
            limited_content.append(f"Total available results in database: {total_results}")
            limited_content.append(f"Free users limited to first {max_results} results")
            limited_content.append("Upgrade to premium for complete results using /premium")
            limited_content.append(f"File generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
            
            return '\n'.join(limited_content), total_results
            
    except Exception as e:
        logger.error(f"Error extracting zip: {e}")
        return None, 0

def create_limited_file(content, keyword, is_premium=False, total_results=0, limited_to=10):
    """Create a limited results file for free users"""
    timestamp = datetime.now().strftime('%H%M%S')
    
    if is_premium:
        filename = f"LOGZILLA_PREMIUM_{keyword.replace(' ', '_')}_{timestamp}.txt"
        header = f"""LOGZILLA PREMIUM RESULTS
════════════════════════════════════════
Search Query: {keyword}
Search Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
User Type: PREMIUM (Full Access)
Total Results: {total_results}
Status: Complete database access
════════════════════════════════════════

"""
    else:
        filename = f"LOGZILLA_FREE_{keyword.replace(' ', '_')}_{timestamp}.txt"
        header = f"""LOGZILLA FREE RESULTS
════════════════════════════════════════
Search Query: {keyword}
Search Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
User Type: FREE (Limited Access)
Results Displayed: {limited_to}/{total_results}
Status: Limited to first {limited_to} results
════════════════════════════════════════

"""
    
    full_content = header + content
    
    with open(filename, 'w', encoding='utf-8') as f:
        f.write(full_content)
    
    return filename

def format_advanced_caption(api_response, keyword, is_premium=False, queue_position=None, 
                           total_results=0, limited_to=10, processing_time=0):
    """Format advanced caption with comprehensive information"""
    
    caption = f"🔍 **LOGZILLA SEARCH RESULTS**\n"
    caption += "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    
    # Search information
    caption += f"**📋 Search Query:** `{keyword}`\n"
    caption += f"**🕒 Search Time:** {datetime.now().strftime('%I:%M %p')}\n"
    caption += f"**👤 User Type:** {'💎 PREMIUM' if is_premium else '🆓 FREE'}\n\n"
    
    # Results information
    if is_premium:
        caption += f"**✅ Results Status:** FULL DATABASE ACCESS\n"
        caption += f"**📊 Total Results:** {total_results} accounts\n"
    else:
        caption += f"**⚠️ Results Status:** LIMITED ACCESS\n"
        caption += f"**📊 Results Displayed:** {limited_to}/{total_results} accounts\n"
        caption += f"**📈 Total Available:** {total_results} accounts in database\n\n"
        
        if total_results > limited_to:
            caption += f"**💡 Note:** Free users limited to first {limited_to} results\n"
            caption += f"**💎 Upgrade:** Use /premium for complete {total_results} results\n"
    
    # API information
    if api_response:
        caption += f"\n**⚙️ API Information:**\n"
        caption += f"• Status: {api_response.get('status', 'unknown').upper()}\n"
        caption += f"• Processing Time: {api_response.get('time_taken_seconds', 0):.1f}s\n"
        if 'info' in api_response:
            caption += f"• Info: {api_response['info']}\n"
    
    # Queue information for free users
    if queue_position and not is_premium:
        pending, processing, completed = db.get_queue_stats()
        caption += f"\n**📊 Queue Statistics:**\n"
        caption += f"• Your Position: #{queue_position}\n"
        caption += f"• Pending Requests: {pending}\n"
        caption += f"• Processing Rate: 1 per minute\n"
    
    # File information
    caption += f"\n**📁 File Information:**\n"
    if is_premium:
        caption += f"• Type: Complete results file\n"
        caption += f"• Contains: All {total_results} accounts\n"
    else:
        caption += f"• Type: Limited results file\n"
        caption += f"• Contains: First {limited_to} of {total_results} accounts\n"
    
    caption += f"\n━━━━━━━━━━━━━━━━━━━━━━━━\n"
    caption += f"**🤖 Bot:** @LOGZILLA_BOT\n"
    caption += f"**👑 Owner:** {OWNER_USERNAME}\n"
    
    return caption

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    username = update.effective_user.username
    
    db.add_user(user_id, username)
    
    welcome_text = f"""
🤖 **LOGZILLA - Advanced OSINT Bot**

**👑 Developed by:** {OWNER_USERNAME}

**📋 COMMAND ACCESS:**
• `/free <keyword>` - **Group only**, limited to 10 results
• `/paid <keyword>` - **Private only**, complete results

**⚡ PROCESSING SYSTEM:**
• Free searches: **Queued** (1 per minute)
• Premium searches: **Immediate**
• Results: **Downloadable files only**

**📊 RESULTS LIMITS:**
• Free: **10 results** from database
• Premium: **All results** from database
• System shows **total available** vs **displayed**

**🛠️ ADMIN COMMANDS:**
• `/admin` - Control panel
• `/whitelist` - Manage groups
• `/addgroup <id>` - Whitelist group
• `/addadmin <id>` - Add admin
• `/addpaid <points> <id>` - Add premium

**💡 EXAMPLES:**
• In group: `/free facebook.com`
• In private: `/paid instagram.com` (premium)

**🔒 SECURITY:** No data shown in chat, only files
"""
    
    await update.message.reply_text(welcome_text, parse_mode='Markdown')

async def free_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Advanced free search with queue system and result limiting"""
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    
    # Check if in group
    if chat_id > 0:
        await update.message.reply_text(
            "❌ **Command Restricted**\n\n"
            "`/free` command works **only in whitelisted groups**.\n"
            "Use `/paid` command in **private chat** for premium search."
        )
        return
    
    # Check if group is whitelisted
    if not db.is_group_whitelisted(chat_id):
        await update.message.reply_text(
            "❌ **Group Not Whitelisted**\n\n"
            "This group is not authorized to use `/free` command.\n"
            "Contact admin to whitelist this group."
        )
        return
    
    if not context.args:
        await update.message.reply_text(
            "📝 **Usage:** `/free <keyword>`\n"
            "**Example:** `/free facebook.com`"
        )
        return
    
    keyword = ' '.join(context.args)
    
    user = db.get_user(user_id)
    is_premium = user[2] if user else False
    
    if not is_premium:
        today_searches = db.get_today_searches(user_id)
        if today_searches >= 5:
            await update.message.reply_text(
                "⏰ **Daily Limit Reached**\n\n"
                "Free users limited to **5 searches per day**.\n"
                "**Upgrade to premium** for unlimited searches:\n"
                "Use `/premium` for details"
            )
            return
    
    # Send initial queuing message
    search_msg = await update.message.reply_text(
        "⏳ **Adding to Processing Queue...**\n\n"
        f"**Search:** `{keyword}`\n"
        "**Status:** Queuing request...\n"
        "**Processing:** 1 request per minute"
    )
    
    # Add to queue
    queue_id = db.add_to_free_queue(user_id, keyword, chat_id, search_msg.message_id)
    queue_position = db.get_queue_position(user_id)
    
    # Update with queue position
    pending, _, completed = db.get_queue_stats()
    
    await search_msg.edit_text(
        f"✅ **Request Queued Successfully**\n\n"
        f"**📋 Search:** `{keyword}`\n"
        f"**📊 Your Position:** #{queue_position} in queue\n"
        f"**⏳ Pending Requests:** {pending}\n"
        f"**✅ Completed Today:** {completed}\n"
        f"**⚡ Processing Rate:** 1 per minute\n\n"
        f"**📢 You will be notified when your search is processed.**\n"
        f"**Estimated wait:** ~{queue_position} minute(s)"
    )

async def process_free_queue():
    """Background task to process free queue"""
    global processing_queue
    
    while True:
        try:
            if processing_queue:
                await asyncio.sleep(10)
                continue
            
            # Get next request from database queue
            next_request = db.get_next_free_request()
            
            if next_request:
                processing_queue = True
                queue_id, user_id, keyword, chat_id, message_id, status, added_time, completed_time = next_request
                
                # Update status to processing
                db.update_queue_status(queue_id, 'processing')
                
                try:
                    # Update user message
                    try:
                        await context.bot.edit_message_text(
                            chat_id=chat_id,
                            message_id=message_id,
                            text=(
                                f"⚡ **Processing Your Search**\n\n"
                                f"**📋 Search:** `{keyword}`\n"
                                f"**👤 User:** #{user_id}\n"
                                f"**🕒 Started:** {datetime.now().strftime('%I:%M:%S %p')}\n"
                                f"**Status:** Making API request...\n\n"
                                f"**⏳ This may take 1-3 minutes for large databases**"
                            )
                        )
                    except:
                        pass
                    
                    # Make API call
                    logger.info(f"Processing free search for user {user_id}: {keyword}")
                    api_response = await AdvancedAPIClient.search_keyword_async(keyword)
                    
                    if not api_response or 'download' not in api_response:
                        error_msg = (
                            f"❌ **Search Failed**\n\n"
                            f"**Search:** `{keyword}`\n"
                            f"**Status:** No results found\n"
                            f"**Reason:** API returned no data\n\n"
                            f"**💡 Try a different keyword or try again later.**"
                        )
                        
                        try:
                            await context.bot.send_message(
                                chat_id=chat_id,
                                text=error_msg
                            )
                            await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
                        except:
                            pass
                        
                        db.update_queue_status(queue_id, 'failed')
                        continue
                    
                    # Download the file
                    logger.info(f"Downloading file for {keyword}")
                    zip_content = await AdvancedAPIClient.download_file_async(api_response['download'])
                    
                    if not zip_content:
                        error_msg = (
                            f"❌ **Download Failed**\n\n"
                            f"**Search:** `{keyword}`\n"
                            f"**Status:** File download error\n"
                            f"**API Status:** {api_response.get('status', 'unknown')}\n\n"
                            f"**💡 Please try again in a few minutes.**"
                        )
                        
                        try:
                            await context.bot.send_message(
                                chat_id=chat_id,
                                text=error_msg
                            )
                            await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
                        except:
                            pass
                        
                        db.update_queue_status(queue_id, 'failed')
                        continue
                    
                    # Extract and limit results to 10 for free users
                    limited_content, total_results = extract_and_limit_results(zip_content, max_results=10)
                    
                    if not limited_content or total_results == 0:
                        error_msg = (
                            f"❌ **No Valid Results**\n\n"
                            f"**Search:** `{keyword}`\n"
                            f"**Status:** No accounts found\n"
                            f"**Database Results:** 0\n\n"
                            f"**💡 Try a different search keyword.**"
                        )
                        
                        try:
                            await context.bot.send_message(
                                chat_id=chat_id,
                                text=error_msg
                            )
                            await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
                        except:
                            pass
                        
                        db.update_queue_status(queue_id, 'completed')
                        continue
                    
                    # Create limited file
                    filename = create_limited_file(
                        limited_content, 
                        keyword, 
                        is_premium=False,
                        total_results=total_results,
                        limited_to=10
                    )
                    
                    # Format advanced caption
                    caption = format_advanced_caption(
                        api_response=api_response,
                        keyword=keyword,
                        is_premium=False,
                        queue_position=None,
                        total_results=total_results,
                        limited_to=10,
                        processing_time=api_response.get('time_taken_seconds', 0)
                    )
                    
                    # Send file to user
                    with open(filename, 'rb') as file:
                        await context.bot.send_document(
                            chat_id=chat_id,
                            document=file,
                            filename=os.path.basename(filename),
                            caption=caption,
                            parse_mode='Markdown'
                        )
                    
                    # Update user search count and history
                    db.update_user_search(user_id)
                    file_size_kb = os.path.getsize(filename) / 1024
                    db.add_search_history(user_id, keyword, total_results, file_size_kb)
                    
                    # Delete the queued message
                    try:
                        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
                    except:
                        pass
                    
                    # Clean up
                    os.remove(filename)
                    
                    # Send completion notification
                    completion_msg = (
                        f"✅ **Search Completed Successfully**\n\n"
                        f"**📋 Search:** `{keyword}`\n"
                        f"**📊 Results:** {total_results} accounts in database\n"
                        f"**📁 Sent:** Limited to 10 results\n"
                        f"**⏱️ Time:** {api_response.get('time_taken_seconds', 0):.1f}s\n"
                        f"**🕒 Completed:** {datetime.now().strftime('%I:%M:%S %p')}\n\n"
                        f"**💎 Want all {total_results} results? Upgrade with `/premium`**"
                    )
                    
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=completion_msg
                    )
                    
                    # Update queue status
                    db.update_queue_status(queue_id, 'completed')
                    
                    logger.info(f"Successfully processed free search for user {user_id}: {keyword}, Results: {total_results}")
                    
                except Exception as e:
                    logger.error(f"Error processing queue item {queue_id}: {e}")
                    try:
                        error_msg = (
                            f"❌ **Processing Error**\n\n"
                            f"**Search:** `{keyword}`\n"
                            f"**Status:** System error\n"
                            f"**Error:** {str(e)[:100]}...\n\n"
                            f"**💡 Please try again or contact support.**"
                        )
                        await context.bot.send_message(chat_id=chat_id, text=error_msg)
                        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
                    except:
                        pass
                    db.update_queue_status(queue_id, 'failed')
                
                finally:
                    processing_queue = False
            
            # Wait before checking next request
            await asyncio.sleep(60)  # Process 1 request per minute
            
        except Exception as e:
            logger.error(f"Queue processor error: {e}")
            processing_queue = False
            await asyncio.sleep(30)

async def paid_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Advanced premium search with complete results"""
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    
    # Check if in private chat
    if chat_id < 0:
        await update.message.reply_text(
            "❌ **Command Restricted**\n\n"
            "`/paid` command works **only in private chat**.\n"
            "Use `/free` command in **groups** for free search."
        )
        return
    
    if not context.args:
        await update.message.reply_text(
            "📝 **Usage:** `/paid <keyword>`\n"
            "**Example:** `/paid instagram.com`"
        )
        return
    
    user = db.get_user(user_id)
    is_premium = user[2] if user else False
    
    if not is_premium:
        await update.message.reply_text(
            "💎 **Premium Feature Only**\n\n"
            "This command requires **premium access**.\n\n"
            "**Benefits:**\n"
            "• Complete results (no 10-limit)\n"
            "• Immediate processing (no queue)\n"
            "• Unlimited daily searches\n\n"
            "Use `/premium` for upgrade information."
        )
        return
    
    # Check premium user rate limit
    current_time = time.time()
    if user_id in premium_user_last_request:
        last_request = premium_user_last_request[user_id]
        time_diff = current_time - last_request
        
        if time_diff < PREMIUM_RATE_LIMIT:
            remaining = PREMIUM_RATE_LIMIT - time_diff
            await update.message.reply_text(
                f"⏳ **Rate Limit**\n\n"
                f"Please wait **{int(remaining)} seconds** before another premium search.\n"
                f"**Current limit:** 1 search per {PREMIUM_RATE_LIMIT} seconds"
            )
            return
    
    premium_user_last_request[user_id] = current_time
    
    keyword = ' '.join(context.args)
    
    search_msg = await update.message.reply_text(
        f"💎 **Premium Search Started**\n\n"
        f"**📋 Search:** `{keyword}`\n"
        f"**👤 User:** Premium Member\n"
        f"**🕒 Started:** {datetime.now().strftime('%I:%M:%S %p')}\n"
        f"**Status:** Processing with priority...\n\n"
        f"**⏳ This may take 1-3 minutes**"
    )
    
    try:
        # Show typing action
        await context.bot.send_chat_action(chat_id=chat_id, action="typing")
        
        # Make API call
        logger.info(f"Processing premium search for user {user_id}: {keyword}")
        api_response = await AdvancedAPIClient.search_keyword_async(keyword)
        
        if not api_response or 'download' not in api_response:
            await search_msg.edit_text(
                f"❌ **Search Failed**\n\n"
                f"**Search:** `{keyword}`\n"
                f"**Status:** No results found\n"
                f"**Reason:** API returned no data\n\n"
                f"**💡 Try a different keyword or contact support.**"
            )
            return
        
        # Download the file
        zip_content = await AdvancedAPIClient.download_file_async(api_response['download'])
        
        if not zip_content:
            await search_msg.edit_text(
                f"❌ **Download Failed**\n\n"
                f"**Search:** `{keyword}`\n"
                f"**Status:** File download error\n"
                f"**API Status:** {api_response.get('status', 'unknown')}\n\n"
                f"**💡 Please try again or contact support.**"
            )
            return
        
        # Extract ALL results for premium users
        limited_content, total_results = extract_and_limit_results(zip_content, max_results=1000000)  # Large number for all results
        
        if not limited_content or total_results == 0:
            await search_msg.edit_text(
                f"❌ **No Valid Results**\n\n"
                f"**Search:** `{keyword}`\n"
                f"**Status:** No accounts found\n"
                f"**Database Results:** 0\n\n"
                f"**💡 Try a different search keyword.**"
            )
            return
        
        # Create complete file for premium user
        filename = create_limited_file(
            limited_content, 
            keyword, 
            is_premium=True,
            total_results=total_results,
            limited_to=total_results
        )
        
        # Format advanced caption
        caption = format_advanced_caption(
            api_response=api_response,
            keyword=keyword,
            is_premium=True,
            queue_position=None,
            total_results=total_results,
            limited_to=total_results,
            processing_time=api_response.get('time_taken_seconds', 0)
        )
        
        # Send file to user
        with open(filename, 'rb') as file:
            await update.message.reply_document(
                document=file,
                filename=os.path.basename(filename),
                caption=caption,
                parse_mode='Markdown'
            )
        
        # Update user search count and history
        db.update_user_search(user_id)
        file_size_kb = os.path.getsize(filename) / 1024
        db.add_search_history(user_id, keyword, total_results, file_size_kb)
        
        # Delete the processing message
        await search_msg.delete()
        
        # Send completion notification
        completion_msg = (
            f"✅ **Premium Search Completed**\n\n"
            f"**📋 Search:** `{keyword}`\n"
            f"**📊 Results:** {total_results} accounts delivered\n"
            f"**📁 File:** Complete database results\n"
            f"**⏱️ Time:** {api_response.get('time_taken_seconds', 0):.1f}s\n"
            f"**🕒 Completed:** {datetime.now().strftime('%I:%M:%S %p')}\n\n"
            f"**💎 Thank you for being a premium member!**"
        )
        
        await update.message.reply_text(completion_msg)
        
        # Clean up
        os.remove(filename)
        
        logger.info(f"Successfully processed premium search for user {user_id}: {keyword}, Results: {total_results}")
        
    except Exception as e:
        logger.error(f"Premium search error for user {user_id}: {e}")
        await search_msg.edit_text(
            f"❌ **System Error**\n\n"
            f"**Search:** `{keyword}`\n"
            f"**Status:** Processing failed\n"
            f"**Error:** {str(e)[:100]}...\n\n"
            f"**💡 Please try again or contact support.**"
        )

# [Rest of the code including myplan, premium_info, stats, admin commands, etc. remains similar but updated with new database fields and improved messages]

async def myplan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user = db.get_user(user_id)
    
    if not user:
        await update.message.reply_text("❌ **User not found.**")
        return
    
    today_searches = db.get_today_searches(user_id)
    user_type = "💎 PREMIUM" if user[2] else "🆓 FREE"
    points = user[3]
    
    # Get user's search history stats
    cursor = db.conn.cursor()
    cursor.execute('SELECT COUNT(*), SUM(results_count) FROM search_history WHERE user_id = ?', (user_id,))
    history = cursor.fetchone()
    total_searches = history[0] or 0
    total_results_viewed = history[1] or 0
    
    plan_text = f"""
📊 **YOUR PLAN DETAILS**

**👤 Account Type:** {user_type}
**⭐ Points Balance:** {points}
**📈 Searches Today:** {today_searches}/5
**📅 Join Date:** {user[6]}

**📋 ACCESS PRIVILEGES:**
• **Commands:** {'/free (group) & /paid (private)' if user[2] else '/free (group only)'}
• **Queue:** {'Immediate processing' if user[2] else 'Queued (1 per minute)'}
• **Daily Limit:** {'Unlimited' if user[2] else '5 searches'}

**📊 RESULTS SYSTEM:**
• **Display Limit:** {'Complete database' if user[2] else 'First 10 results'}
• **Total Shown:** {'All available' if user[2] else '10/total'}
• **File Type:** {'Complete results' if user[2] else 'Limited preview'}

**📈 YOUR STATISTICS:**
• **Total Searches:** {total_searches}
• **Total Results Viewed:** {total_results_viewed}
• **Average per Search:** {total_results_viewed/total_searches:.1f if total_searches > 0 else 0}

**💎 UPGRADE BENEFITS:**
• Immediate processing (no queue)
• Complete results (no 10-limit)
• Unlimited daily searches
• Private chat access (/paid)

Use `/premium` for upgrade information.
"""
    
    await update.message.reply_text(plan_text)

# [Continue with other functions...]

def main():
    application = Application.builder().token(BOT_TOKEN).build()
    
    # Start queue processor as background task
    loop = asyncio.get_event_loop()
    loop.create_task(process_free_queue())
    
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("free", free_search))
    application.add_handler(CommandHandler("paid", paid_search))
    # [Add other command handlers...]
    
    print("🤖 LOGZILLA Advanced Bot is running...")
    application.run_polling()

if __name__ == '__main__':
    main()
