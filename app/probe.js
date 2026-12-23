(() => {
 if (location.protocol !== 'https:' || !['youtube.com','www.youtube.com','m.youtube.com','music.youtube.com'].includes(location.hostname)) return JSON.stringify(null);
 const video = document.querySelector('#movie_player video.html5-main-video') || document.querySelector('video');
 const url = new URL(location.href);
 const id = url.searchParams.get('v') || (url.pathname.startsWith('/shorts/') ? url.pathname.split('/')[2] : '');
 if (!video || !id) return JSON.stringify(null);
 const adShowing = Boolean(document.querySelector('.ad-showing'));
 // During an in-stream ad the <video> duration/position describe the ad.
 // Prefer YouTube's content metadata so the journal stays populated without
 // crediting the ad as watched content.
 const details = window.ytInitialPlayerResponse?.videoDetails;
 const player = video.closest('#movie_player');
 let current;
 try { current = player?.getVideoData?.(); } catch (_) {}
 if (!adShowing && current?.video_id && current.video_id !== id) return JSON.stringify(null);
 const matched = current?.video_id === id ? current : details?.videoId === id ? details : null;
 const playerArgs = window.ytplayer?.config?.args;
 const responseDuration = details?.videoId === id ? Number(details.lengthSeconds) : 0;
 const argsDuration = playerArgs?.video_id === id ? Number(playerArgs.length_seconds) : 0;
 const configuredDuration = Math.max(responseDuration, argsDuration);
 const mediaDuration = Number.isFinite(video.duration) ? video.duration : 0;
 const duration = configuredDuration > 0 ? configuredDuration :
   (adShowing || (current?.video_id !== id && details?.videoId && details.videoId !== id &&
    document.querySelector('ytd-watch-flexy[video-id]')?.getAttribute('video-id') !== id) ? 0 : mediaDuration);
 const metaDuration = document.querySelector('meta[itemprop="duration"]')?.content || '';
 const parsedMeta = /^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?$/i.exec(metaDuration);
 const durationFromMeta = parsedMeta ? Number(parsedMeta[1] || 0)*3600 + Number(parsedMeta[2] || 0)*60 + Number(parsedMeta[3] || 0) : 0;
 const contentDuration = duration || (current?.video_id === id || details?.videoId === id ? durationFromMeta : 0);
 const rect = video.getBoundingClientRect();
 const watch = document.querySelector('ytd-watch-flexy[video-id]');
 const watchMatches = watch?.getAttribute('video-id') === id;
 return JSON.stringify({id, title:matched?.title || document.querySelector('h1.ytd-watch-metadata')?.innerText || document.title.replace(/ - YouTube$/, ''),
  channel:matched?.author || (document.querySelector('ytd-watch-flexy[video-id]')?.getAttribute('video-id') === id ?
    document.querySelector('ytd-watch-metadata #owner #channel-name a')?.textContent : '') || '',
  classificationTitle:matched?.title || (watchMatches ? watch.querySelector('h1.ytd-watch-metadata')?.innerText : '') || '',
  videoRect:[rect.x,rect.y,rect.width,rect.height].map(Math.round),
  ended:!adShowing && video.ended, ready:video.readyState>=1,
  duration:contentDuration, position:adShowing ? 0 : video.currentTime,
  clock:performance.now(), playing:!adShowing && !video.paused && !video.ended && video.readyState>=3,
  seeking:!adShowing && video.seeking, rate:adShowing ? 1 : video.playbackRate, adShowing});
})()
