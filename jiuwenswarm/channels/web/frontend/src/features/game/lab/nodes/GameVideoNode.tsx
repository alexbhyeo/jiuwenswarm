import { Handle, Position, type NodeProps } from '@xyflow/react';
import { useTranslation } from 'react-i18next';
import { useGameLabActions } from '../GameLabActionsContext';
import type { GameVideoNodeData } from '../labTypes';
import { rawFileUrl } from './gameRawFileUrl';

const trashIcon = (
  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
    <path d="M3 6h18M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2m3 0-.9 14a2 2 0 0 1-2 1.9H6.9a2 2 0 0 1-2-1.9L4 6" />
  </svg>
);

/** A video asset on the canvas: dragged in from the rail's 视频 category or
 *  uploaded on a video-to-motion card. Its `video` handle feeds that card. */
export function GameVideoNode({ id, data }: NodeProps & { data: GameVideoNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();

  return (
    <div className="game-lab-node game-lab-node--image game-lab-node--video" data-testid="game-workshop-lab-video-node">
      <div className="game-lab-node-media">
        <video
          src={rawFileUrl(data.filePath)}
          className="nodrag"
          muted
          loop
          playsInline
          controls
          preload="metadata"
          data-testid="game-workshop-lab-video-node-player"
        />
        <button
          type="button"
          className="game-lab-node-delete"
          title={t('common.delete')}
          onClick={() => actions.deleteNode(id)}
          data-testid="game-workshop-lab-video-node-delete"
        >
          {trashIcon}
        </button>
      </div>
      <div className="game-lab-node-name" data-testid="game-workshop-lab-video-node-name">
        {data.name}
      </div>
      <Handle type="source" position={Position.Right} id="video" />
    </div>
  );
}
